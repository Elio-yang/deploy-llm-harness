// One fixed MOSS text-to-image operation. stdin is a binary frame from moss.py.
// The only bytes sent back are packed RGB, or a known test vector for --check.
#include "stable-diffusion.h"
#include <arpa/inet.h>
#include <array>
#include <atomic>
#include <cuda_runtime_api.h>
#include <cublas_v2.h>
#include <ggml.h>
#include <cstdint>
#include <cstdio>
#include <cerrno>
#include <seccomp.h>
#include <sys/stat.h>
#include <cstring>
#include <filesystem>
#include <memory>
#include <string>
#include <sys/resource.h>
#include <unistd.h>
#include <stdexcept>
#include "tokenizers/tokenizer.h"

// Single-job process. Match the complete normalized literal, including its tail,
// against the unmasked IDs at the MOSS encoder boundary. No text leaves memory.
static std::string expected_caption;
static std::atomic<bool> complete{false}, overflow{false};
void moss_overflow() {
    overflow.store(true);
    throw std::length_error("prompt_too_long");
}
void moss_check_caption(Tokenizer &tok, const std::vector<int> &ids, const std::vector<float> &mask) {
    if (ids.empty() || (!mask.empty() && mask.size() != ids.size())) moss_overflow();
    std::vector<int> active;
    for (size_t i = 0; i < ids.size(); ++i)
        if (mask.empty() || mask[i] != 0.0f) active.push_back(ids[i]);
    std::string decoded;
    if (!tok.decode(active, decoded)) moss_overflow();
    // Guidance also encodes an empty negative prompt.
    if (!expected_caption.empty() && decoded.find(expected_caption) != std::string::npos)
        complete.store(true);
}

namespace {
// moss.sh starts the worker from this checkout's private runtime directory.
const std::string root = std::filesystem::canonical("../models-private/moss-image-uncensored-q8").string() + "/";
const std::array<std::string, 4> paths = {
    std::string(root) + "MOSS-Image-Uncensored-Q8_0.gguf",
    std::string(root) + "Qwen3.5-9B-Q8_0.gguf",
    std::string(root) + "tokenizer/tokenizer.json",
    std::string(root) + "vae/flux2-vae.safetensors"
};

bool permit(const char *path, sd_dgl_file_access_t kind, void *) {
    if (!path || (kind != SD_DGL_FILE_READ && kind != SD_DGL_FILE_READ_MODEL)) return false;
    for (const auto &allowed : paths) if (allowed == path) return true;
    return false;
}

bool dimensions(uint32_t w, uint32_t h) {
    if (w < h) return dimensions(h, w);
    return (w == 768 && h == 768) ||
           (w == 1024 && (h == 576 || h == 768 || h == 1024)) ||
           (w == 1152 && h == 768);
}

// This child receives only a pipe for input/output. Do not allow subprocesses,
// listeners or external requests, even in a transitive dependency.
bool restrict_worker(int output) {
    struct stat st{};
    if (fstat(output, &st) || !S_ISFIFO(st.st_mode)) return false;
    scmp_filter_ctx filter = seccomp_init(SCMP_ACT_ALLOW);
    if (!filter) return false;
    const auto deny = SCMP_ACT_ERRNO(EPERM);
    bool ok = seccomp_attr_set(filter, SCMP_FLTATR_CTL_TSYNC, 1) == 0;
    // Driver discovery may use socket() for local interface ioctls. Reject
    // connection, listen and datagram operations, including DNS and loopback.
    for (const int syscall : {SCMP_SYS(execve), SCMP_SYS(execveat), SCMP_SYS(listen),
                              SCMP_SYS(connect), SCMP_SYS(sendmsg), SCMP_SYS(sendmmsg),
                              SCMP_SYS(sendto), SCMP_SYS(io_uring_setup)})
        ok &= seccomp_rule_add(filter, deny, syscall, 0) == 0;
    ok = ok && seccomp_load(filter) == 0;
    seccomp_release(filter);
    return ok;
}

struct Request {
    uint32_t w, h, steps, seed;
    std::string text;
};

bool input(Request &q) {
    uint32_t fields[5];
    if (fread(fields, 1, sizeof(fields), stdin) != sizeof(fields)) return false;
    for (auto &v : fields) v = ntohl(v);
    const auto n = fields[4];
    if (n > 16384) moss_overflow();
    if (n == 0 || !dimensions(fields[0], fields[1]) ||
        (fields[2] < 1 || fields[2] > 80) || fields[3] > INT32_MAX) return false;
    q = {fields[0], fields[1], fields[2], fields[3], std::string(n, '\0')};
    if (fread(q.text.data(), 1, n, stdin) != n || fgetc(stdin) != EOF || ferror(stdin)) return false;
    // Same ordered substitutions as caption(), after the raw frame bound.
    for (const auto &pair : {std::make_pair("<->", "↔"), std::make_pair("->", "→"),
                              std::make_pair("<-", "←")}) {
        const size_t len = strlen(pair.first);
        size_t pos = 0;
        std::string expanded;
        for (;;) {
            size_t next = q.text.find(pair.first, pos);
            expanded.append(q.text, pos, next - pos);
            if (next == std::string::npos) break;
            expanded += pair.second;
            pos = next + len;
        }
        q.text.swap(expanded);
    }
    for (unsigned char c : q.text)
        if ((c < 32 && c != '\n') || c == 127 || c == 92 || c == 96) return false;
    if (q.text.find("://") != std::string::npos) return false;
    for (size_t i = 0; i + 1 < q.text.size(); ++i) {
        if (q.text[i] != '<') continue;
        const char next = q.text[i + 1];
        if ((next >= 'a' && next <= 'z') || (next >= 'A' && next <= 'Z') ||
            strchr("|/!_?", next)) return false;
    }
    // Brackets in plain diagram labels must not become attention weights.
    expected_caption = q.text;
    std::string literal;
    for (char c : q.text) {
        if (c == '(' || c == ')' || c == '[' || c == ']') literal += '\\';
        literal += c;
    }
    q.text.swap(literal);
    return true;
}

bool options(const Request &q, sd_ctx_opt_t *ctx, sd_img_gen_opt_t *im) {
    if (!ctx || !im) return false;
    const char *keys[] = {"diffusion_model_path", "llm_path", "tokenizer", "vae_path"};
    for (size_t i = 0; i < paths.size(); ++i)
        if (sd_opt_set_string(ctx, keys[i], paths[i].c_str()) != SD_STATUS_OK) return false;
    return sd_opt_set_string(ctx, "backend", "cuda0") == SD_STATUS_OK &&
           sd_opt_set_string(ctx, "params_backend", "cuda0") == SD_STATUS_OK &&
           sd_opt_set_int(ctx, "n_threads", 8) == SD_STATUS_OK &&
           sd_opt_set_string(im, "prompt", q.text.c_str()) == SD_STATUS_OK &&
           sd_opt_set_string(im, "negative_prompt", "") == SD_STATUS_OK &&
           sd_opt_set_int(im, "width", q.w) == SD_STATUS_OK &&
           sd_opt_set_int(im, "height", q.h) == SD_STATUS_OK &&
           sd_opt_set_int(im, "batch_count", 1) == SD_STATUS_OK &&
           sd_opt_set_int(im, "seed", q.seed) == SD_STATUS_OK &&
           sd_opt_set_int(im, "sample.steps", q.steps) == SD_STATUS_OK &&
           sd_opt_set_string(im, "sample.method", "euler") == SD_STATUS_OK &&
           sd_opt_set_string(im, "sample.scheduler", "discrete") == SD_STATUS_OK &&
           sd_opt_set_float(im, "sample.guidance.txt_cfg", 3.0) == SD_STATUS_OK;
}

bool emit(const sd_tensor_t *image, int64_t w, int64_t h, int fd) {
    if (!image || sd_tensor_type(image) != SD_TENSOR_U8 || sd_tensor_rank(image) != 3 ||
        sd_tensor_dim(image, 0) != 3 || sd_tensor_dim(image, 1) != w || sd_tensor_dim(image, 2) != h ||
        sd_tensor_byte_size(image) != size_t(w * h * 3) || !sd_tensor_data(image)) return false;
    const auto *p = static_cast<const uint8_t *>(sd_tensor_data(image));
    size_t remaining = sd_tensor_byte_size(image);
    while (remaining) {
        auto n = write(fd, p, remaining);
        if (n <= 0) return false;
        remaining -= n;
        p += n;
    }
    return true;
}

// Native log text never leaves the process. Retain fixed diagnostic flags only.
std::atomic<unsigned> faults{0};
std::atomic<unsigned> cuda_line{0};
int emergency_fd = -1;

// ggml aborts bypass ordinary API error handling. Return just the source
// location and fixed flags. Do not forward user text, tensor data or traces.
void fatal(const char *msg) {
    char unit[64] = "unknown";
    unsigned line = 0;
    if (msg) {
        const char *colon = strchr(msg, ':');
        if (colon) {
            const char *base = colon;
            while (base > msg && base[-1] != '/') --base;
            if (sscanf(base, "%63[a-zA-Z0-9._-]:%u", unit, &line) != 2) line = 0;
        }
    }
    dprintf(emergency_fd, "%u source %s CUDAline %u flags %u\n",
            line, unit, cuda_line.load(), faults.load());
    _exit(29);
}
void silent(sd_log_level_t level, const char *msg, void *) {
    if (!msg || level != SD_LOG_ERROR) return;
    if (strstr(msg, "current device:")) {
        auto colon = strrchr(msg, ':');
        if (colon) cuda_line.store(unsigned(atoi(colon + 1)));
    }
    unsigned bit = 1;
    for (const auto *tag : {"backend config", "cuda", "failed to initialize", "not found",
                             "tensor", "weight", "alloc", "memory", "unsupported", "model",
                             "CUDA", "tokenizer", "shape", "type", "parameter", "GGUF",
                             "Qwen", "driver", "version", "unknown", "operating system", "CUBLAS", "invalid", "illegal", "kernel", "argument", "assert", "permission", "not supported"}) {
        if (strstr(msg, tag)) faults.fetch_or(bit);
        bit <<= 1;
    }
}

// On failure report only fixed categories, never the message or generation program.
int failed(int fd, int code, sd_status_t status) {
    const char *msg = sd_get_last_error();
    std::string report = std::to_string(int(status)) + " flags " + std::to_string(faults.load());
    if (msg) {
        for (const char *tag : {"CUDA", "cuda", "device", "backend", "unknown", "unsupported",
               "not found", "denied", "model", "tensor", "load", "memory", "tokenizer", "vocab",
               "encoder", "family", "dimension", "shape", "invalid", "predict", "sampl", "VAE",
               "dtype", "type", "require", "weight", "gguf", "diffusion", "input", "parse",
               "parameter", "model_path", "access", "path", "unable", "file", "scheduler"})
            if (strstr(msg, tag)) report += std::string(" ") + tag;
    }
    report += "\n";
    if (write(fd, report.data(), report.size()) < 0) return 27;
    return code;
}

int run(int fd, bool check) {
    Request req{};
    if (!input(req)) return 11;
    using Options = std::unique_ptr<sd_opt_t, decltype(&sd_opt_free)>;
    Options ctx_opt(sd_ctx_opt_create(), sd_opt_free);
    Options im_opt(sd_img_gen_opt_create(), sd_opt_free);
    if (!options(req, ctx_opt.get(), im_opt.get())) return 12;
    if (check) {
        // Only metadata, argument setters, access policy and CPU tensor transport.
        for (const auto &p : paths)
            if (!permit(p.c_str(), SD_DGL_FILE_READ_MODEL, nullptr) ||
                permit(p.c_str(), SD_DGL_FILE_WRITE, nullptr)) return 13;
        if (permit("other", SD_DGL_FILE_READ, nullptr)) return 13;
        const int64_t shape[] = {3, 2, 1};
        const uint8_t sample[] = {0, 1, 2, 253, 254, 255};
        std::unique_ptr<sd_tensor_t, decltype(&sd_tensor_free)> tensor(
            sd_tensor_create(SD_TENSOR_U8, 3, shape, sample, sizeof(sample)), sd_tensor_free);
        return emit(tensor.get(), 2, 1, fd) ? 0 : 14;
    }
    sd_ctx_t *handle = nullptr;
    auto created = sd_ctx_create(ctx_opt.get(), &handle);
    if (created != SD_STATUS_OK || !handle) return failed(fd, 20, created);
    std::unique_ptr<sd_ctx_t, decltype(&sd_ctx_free)> ctx(handle, sd_ctx_free);
    if (sd_ctx_set_file_access_callback(ctx.get(), permit, nullptr) != SD_STATUS_OK) return 21;
    sd_result_t *images = nullptr;
    auto status = sd_generate_image(ctx.get(), im_opt.get(), &images);
    std::unique_ptr<sd_result_t, decltype(&sd_result_free)> result(images, sd_result_free);
    if (overflow.load() || (status == SD_STATUS_OK && !complete.load())) return 30;
    if (status == SD_STATUS_OUT_OF_MEMORY) return 22;
    if (status == SD_STATUS_LOAD_FAILED) return failed(fd, 23, status);
    if (status != SD_STATUS_OK || !result) return failed(fd, 24, status);
    if (sd_result_get_kind(images) != SD_RESULT_IMAGE || sd_result_get_image_count(images) != 1) return 25;
    return emit(sd_result_get_image(images, 0), req.w, req.h, fd) ? 0 : 26;
}
} // namespace

int main(int argc, char **argv) {
    const bool check = argc == 2 && strcmp(argv[1], "--check") == 0;
    if (!check && argc != 1) return 10;
    const int output = dup(STDOUT_FILENO);
    const rlimit zero{0, 0};
    if (output < 0 || !freopen("/dev/null", "w", stdout) || !freopen("/dev/null", "w", stderr) ||
        setrlimit(RLIMIT_CORE, &zero)) return 10;
    emergency_fd = output;
    ggml_set_abort_callback(fatal);
    sd_set_log_callback(silent, nullptr, false);
    // CUDA may need anonymous shared memory during initialization. No input is
    // read before all restrictions on the image path are in force.
    cublasHandle_t initial = nullptr;
    if (!check) {
        int count = 0;
        auto result = cudaGetDeviceCount(&count);
        if (result == cudaSuccess && count == 1) result = cudaSetDevice(0);
        if (result != cudaSuccess || count != 1) {
            if (dprintf(output, "%d devices %d\n", int(result), count) < 0) return 27;
            return 28;
        }
        const auto blas = cublasCreate(&initial);
        if (blas != CUBLAS_STATUS_SUCCESS) {
            if (dprintf(output, "%d blas_init\n", int(blas)) < 0) return 27;
            return 28;
        }
    }
    if (setrlimit(RLIMIT_FSIZE, &zero) || !restrict_worker(output)) return 10;
    if (initial) {
        cublasHandle_t verify = nullptr;
        const auto blas = cublasCreate(&verify);
        if (blas != CUBLAS_STATUS_SUCCESS) {
            if (dprintf(output, "%d blas_recheck\n", int(blas)) < 0) return 27;
            return 28;
        }
        cublasDestroy(verify);
        cublasDestroy(initial);
    }
    try { return run(output, check); } catch (...) { return overflow.load() ? 30 : 27; }
}

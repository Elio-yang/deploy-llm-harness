"""One local text-only request via the pinned Mistral preview fork, no API server."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from protocol import MODELS, Failure, available, bundle, header, info, need, number, safefile, serve

ROOT = MODELS / "mistral5-nano-spellbreaker"
LIMIT = 32768
EFFORTS = ("low", "high", "max")


def validate(req):
    need(set(req) == {"id", "messages", "temperature", "max_tokens", "effort"})
    messages = req["messages"]
    need(type(messages) is list and 1 <= len(messages) <= 256 and req["effort"] in EFFORTS)
    temperature = req["temperature"]
    need(type(temperature) in (int, float) and 0 <= temperature <= 2)
    for i, m in enumerate(messages):
        need(type(m) is dict and set(m) == {"role", "content"})
        need(m["role"] in ("system", "user", "assistant") and (i == 0 or m["role"] != "system"))
        need(type(m["content"]) is str and m["content"].strip() and "\0" not in m["content"])
    need(messages[-1]["role"] == "user")
    return dict(messages=messages, max_tokens=number(req["max_tokens"], 1, 8192),
                temperature=temperature, effort=req["effort"])


def inspect_bundle():
    bundle(ROOT)
    for name in ("params.json", "tekken.json", "consolidated.safetensors.index.json"):
        safefile(ROOT / name)
    index = json.loads((ROOT / "consolidated.safetensors.index.json").read_bytes())["weight_map"]
    files = {f"consolidated-{i:05d}-of-00004.safetensors" for i in range(1, 5)}
    need(set(index.values()) == files, "invalid_weights")
    need({p.name for p in ROOT.glob("*.safetensors")} == files, "invalid_weights")
    for name in files:
        need(set(header(ROOT / name)) == {k for k, v in index.items() if v == name}, "bad_index")
    return {"shards": len(files), "weight_bytes": sum((ROOT / p).stat().st_size for p in files)}


def dependencies():
    import torch, vllm, mistral_common, humming, flashinfer
    import vllm._C_stable_libtorch
    import vllm._moe_C_stable_libtorch
    import vllm.vllm_flash_attn._vllm_fa3_C
    from vllm import LLM, SamplingParams
    from vllm.models.mistral.mistral_large5 import MistralLarge5ForConditionalGeneration
    from vllm.tokenizers.mistral import MistralTokenizer
    need("sm_90" in torch._C._cuda_getArchFlags(), "sm90_unavailable")
    return {"torch": torch.__version__, "vllm": vllm.__version__, "sm90": True,
            "mistral_common": mistral_common.__version__, "humming": humming.__version__,
            "flashinfer": flashinfer.__version__, "model": MistralLarge5ForConditionalGeneration.__name__}


def tokenizer():
    from vllm.tokenizers.mistral import MistralTokenizer
    return MistralTokenizer.from_pretrained(str(ROOT), trust_remote_code=False, local_files_only=True)


def tokens(tok, messages, effort):
    return tok.apply_chat_template(messages, add_generation_prompt=True, reasoning_effort=effort)


def final_text(raw):
    # Use Tekken's special-token-preserving decode. Reject unfinished thinking or tool calls.
    clean = raw.rsplit("[/THINK]", 1)[-1].rsplit("</think>", 1)[-1].strip()
    need(clean and not any(tag in clean for tag in ("[THINK]", "<think>", "[TOOL_CALLS]")),
         "incomplete_answer")
    return clean


def generate(values):
    inspect_bundle()
    available(91300)
    from vllm import LLM, SamplingParams
    tok = tokenizer()
    ids = tokens(tok, values["messages"], values["effort"])
    need(len(ids) + values["max_tokens"] <= LIMIT, "context_too_long")
    model = LLM(model=str(ROOT), config_format="mistral", tokenizer_mode="mistral",
                load_format="mistral", trust_remote_code=False, tensor_parallel_size=1,
                enforce_eager=True, max_model_len=LIMIT, max_num_seqs=1,
                gpu_memory_utilization=0.90, enable_prefix_caching=False,
                disable_log_stats=True, language_model_only=True, allowed_media_domains=[])
    sampling = SamplingParams(max_tokens=values["max_tokens"], temperature=values["temperature"],
                              min_p=0.005, top_p=1.0, skip_special_tokens=False)
    output, = model.generate([{"prompt_token_ids": ids}], sampling, use_tqdm=False)
    response, = output.outputs
    need(response.finish_reason == "stop", "incomplete_answer")
    raw = tok.decode(list(response.token_ids), skip_special_tokens=False)
    answer = final_text(raw.removesuffix("</s>"))
    return {"text": answer}


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "--serve"
    if mode == "--serve":
        serve(validate, generate)
    elif mode == "--check":
        info(dependencies())
    elif mode == "--inspect":
        info(inspect_bundle())
    elif mode == "--load-cpu":
        details = inspect_bundle()
        from vllm.transformers_utils.config import get_config
        config = get_config(str(ROOT), trust_remote_code=False, config_format="mistral")
        tok = tokenizer()
        probes = [tokens(tok, [{"role":"user", "content":"Offline tokenizer test."}], e) for e in EFFORTS]
        need(len({tuple(row) for row in probes}) == 3, "effort_not_distinct")
        info({**details, "classes": config.architectures, "distinct_efforts": 3})
    else:
        raise Failure("invalid_mode")


if __name__ == "__main__":
    try:
        main()
    except Failure as exc:
        info({"error": str(exc)})
        sys.exit(1)

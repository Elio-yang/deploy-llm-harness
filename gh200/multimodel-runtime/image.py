"""Private offline Qwen-Image-2.1 text-to-image process. Fixed paths and classes."""
import base64
import io
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from protocol import MODELS, Failure, available, bundle, header, info, need, number, safefile, serve

ROOT = MODELS / "qwen-image-omni-v02"
MAX_PROMPT = 16_384


def validate(req):
    need(set(req) == {"id", "prompt", "width", "height", "steps", "seed"})
    prompt = req["prompt"]
    need(type(prompt) is str and prompt.strip() and "\0" not in prompt)
    try:
        need(len(prompt.encode("utf-8")) <= MAX_PROMPT, "prompt_too_long")
    except UnicodeEncodeError:
        raise Failure("invalid_request") from None
    w, h = (number(req[key], 256, 1536) for key in ("width", "height"))
    need(w % 32 == h % 32 == 0 and w*h <= 1536*1024)
    return dict(prompt=prompt, width=w, height=h, num_inference_steps=number(req["steps"], 1, 80),
                seed=number(req["seed"], -(2**63), 2**64-1))


def inspect_bundle():
    bundle(ROOT)
    for name in ("scheduler/scheduler_config.json", "processor/tokenizer_config.json",
                 "processor/tokenizer.json", "transformer/config.json", "vae/config.json",
                 "text_encoder/config.json"):
        safefile(ROOT / name)
    total = 0
    tensors = {}
    for name in ("transformer", "vae", "text_encoder"):
        files = list((ROOT / name).glob("*.safetensors"))
        need(files, "model_not_ready")
        tensors[name] = sum(len(header(f)) for f in files)
        total += sum(p.stat().st_size for p in files)
    return {"tensors": tensors, "weight_bytes": total}


def dependencies():
    import torch, torchvision, transformers, diffusers
    from diffusers import (AutoencoderKLQwenImage21, FlowMatchEulerDiscreteScheduler,
                           QwenImage21Pipeline, QwenImage21Transformer2DModel)
    from transformers import Qwen3VLForConditionalGeneration, Qwen3VLProcessor
    need("sm_90" in torch._C._cuda_getArchFlags(), "sm90_unavailable")
    return {"torch": torch.__version__, "torchvision": torchvision.__version__,
            "transformers": transformers.__version__, "diffusers": diffusers.__version__,
            "pipeline": QwenImage21Pipeline.__name__, "sm90": True}


def load():
    import torch
    from diffusers import (AutoencoderKLQwenImage21, FlowMatchEulerDiscreteScheduler,
                           QwenImage21Pipeline, QwenImage21Transformer2DModel)
    from transformers import Qwen3VLForConditionalGeneration, Qwen3VLProcessor
    weights = dict(local_files_only=True, use_safetensors=True, low_cpu_mem_usage=True)
    # Never import a model repository's pipeline, model class, or custom Python.
    processor = Qwen3VLProcessor.from_pretrained(str(ROOT / "processor"),
                                                local_files_only=True, trust_remote_code=False)
    scheduler = FlowMatchEulerDiscreteScheduler.from_pretrained(str(ROOT / "scheduler"), local_files_only=True)
    encoder = Qwen3VLForConditionalGeneration.from_pretrained(str(ROOT / "text_encoder"),
              local_files_only=True, use_safetensors=True, dtype=torch.bfloat16, trust_remote_code=False)
    transformer = QwenImage21Transformer2DModel.from_pretrained(str(ROOT / "transformer"),
                                                           torch_dtype=torch.bfloat16, **weights)
    vae = AutoencoderKLQwenImage21.from_pretrained(str(ROOT / "vae"), torch_dtype=torch.bfloat16, **weights)
    for module in (encoder, transformer, vae):
        module.eval().requires_grad_(False)
        need(not any(t.is_meta for t in module.parameters()), "unloaded_weights")
    pipeline = QwenImage21Pipeline(scheduler=scheduler, vae=vae, text_encoder=encoder,
                                  processor=processor, transformer=transformer)
    pipeline.set_progress_bar_config(disable=True)
    return pipeline


def encode(image, size):
    need(image.size == size and image.mode in ("RGB", "RGBA"), "bad_image")
    with io.BytesIO() as out:
        image.save(out, format="PNG")
        return {"png_base64": base64.b64encode(out.getbuffer()).decode("ascii")}


def extend_positions(rope, text_length):
    # The target block uses positive index text_length. Diffusers keeps the
    # negative spatial coordinates at the very end and indexes them from -1.
    import torch
    start = len(rope.freqs[0]) - 1024
    if text_length < start:
        return
    need(start >= 8192 and len(rope.axes_dim) == len(rope.freqs) and
         all(len(f) == start + 1024 for f in rope.freqs), "prompt_too_long")
    positions = torch.arange(start, text_length + 1, device="cpu")
    rope.freqs = [
        torch.cat((freq[:start], rope.rope_params(positions, dim, rope.theta).to(freq), freq[start:]))
        for dim, freq in zip(rope.axes_dim, rope.freqs)
    ]


def checked_embeddings(pipe, prompt, device):
    # Compare the real masked encoder input with an independent untruncated
    # tokenization of the installed pipeline's exact text-only template.
    tok = pipe.processor.tokenizer
    text = pipe.prompt_template_t2i.format(prompt)
    expected = tok.encode(text, truncation=False, padding=False)
    limit = min(tok.model_max_length, pipe.text_encoder.config.text_config.max_position_embeddings)
    need(len(expected) <= limit, "prompt_too_long")
    need(tok.decode(expected, skip_special_tokens=False, clean_up_tokenization_spaces=False) == text,
         "prompt_encoding_mismatch")
    checked = False

    def verify(module, args, kwargs):
        nonlocal checked
        ids = kwargs["input_ids"][kwargs["attention_mask"].bool()].tolist()
        need(len(ids) == len(expected), "prompt_too_long")
        need(ids == expected, "prompt_encoding_mismatch")
        checked = True

    hook = pipe.text_encoder.register_forward_pre_hook(verify, with_kwargs=True)
    try:
        embeds, mask, images = pipe.encode_prompt(prompt=prompt, device=device)
    finally:
        hook.remove()
    # The only intentional crop removes leading system tokens, never user text.
    length = len(expected) - pipe._drop_idx
    need(checked and embeds.shape[1] == length, "prompt_too_long")
    need(not images.any(), "invalid_request")
    extend_positions(pipe.transformer.pos_embed, length)
    return dict(prompt_embeds=embeds, prompt_embeds_mask=mask)


def generate(values):
    details = inspect_bundle()
    available(max(24576, (details["weight_bytes"] >> 20) + 8192))
    import torch
    need(torch.cuda.is_available(), "cuda_unavailable")
    pipeline = load().to("cuda:0")
    seed = values.pop("seed")
    generator = torch.Generator("cuda:0").manual_seed(seed)
    with torch.inference_mode():
        embeds = checked_embeddings(pipeline, values.pop("prompt"), "cuda:0")
        result = pipeline(**values, **embeds, generator=generator, output_type="pil")
    return encode(result.images[0], (values["width"], values["height"]))


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "--serve"
    if mode == "--serve":
        return serve(validate, generate)
    if mode == "--check":
        info(dependencies())
    elif mode == "--inspect":
        info(inspect_bundle())
    elif mode == "--load-cpu":
        details = inspect_bundle()
        pipe = load()
        info({**details, "device": str(pipe.device)})
    else:
        raise Failure("invalid_mode")


if __name__ == "__main__":
    try:
        main()
    except Failure as exc:
        info({"error": str(exc)})
        sys.exit(1)

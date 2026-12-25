"""Recompile just the pinned MOSS conditioner, leaving the source and archives intact."""
from pathlib import Path
import hashlib
import json
import shlex
import subprocess
import sys

base, out = (Path(p).resolve() for p in sys.argv[1:])
source = base / "upstream/src/conditioning/llm_conditioner.cpp"
build = base / "build135"
raw = source.read_bytes()
if hashlib.sha256(raw).hexdigest() != "e9bcbd29619900e86eeb222eccb50905a3b6eb80cbf635ad2f0b94835c77ea6c":
    raise SystemExit("wrong conditioner revision")
text = raw.decode()


def replace(old, new):
    global text
    if text.count(old) != 1:
        raise SystemExit("unexpected conditioner layout " + old[:45])
    text = text.replace(old, new)


prefix = """} else if (version == VERSION_MOSS_IMAGE) {
            prompt_template_encode_start_idx = 0;
            max_length                       = """
replace(prefix + "4096;", prefix + "static_cast<int>(llm->config.max_position_embeddings);")
replace("struct LLMEmbedder : public Conditioner {", """
extern void moss_check_caption(Tokenizer&, const std::vector<int>&, const std::vector<float>&);
extern void moss_overflow();
struct LLMEmbedder : public Conditioner {""")
# The tokenizer may otherwise clip at padding time. The templated-input path
# uses prepare_prompt, which checks max_length before it returns any tokens.
pad = "tokenizer->pad_tokens(tokens, &weights, &mask, min_length, max_length);"
replace(pad, """if (version == VERSION_MOSS_IMAGE && tokens.size() > max_length) moss_overflow();
        """ + pad)
ids = "\n        sd::Tensor<int32_t> input_ids({static_cast<int64_t>(tokens.size())}, tokens);"
replace(ids, """
        if (version == VERSION_MOSS_IMAGE) {
            if (tokens.size() > static_cast<size_t>(llm->config.max_position_embeddings)) moss_overflow();
            moss_check_caption(*tokenizer, tokens, mask);
        }
        """ + ids)
overlay = out / "moss-conditioner.cpp"
overlay.write_text(text)
row, = (x for x in json.loads((build / "compile_commands.json").read_text()) if x["file"] == str(source))
cmd = shlex.split(row["command"])
cmd[cmd.index("-o")+1] = str(out / "limits.o")
cmd[cmd.index(str(source))] = str(overlay)
subprocess.run(cmd, cwd=build, check=True)

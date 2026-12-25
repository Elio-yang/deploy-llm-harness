"""Offline only. Run in the private image env with CUDA_VISIBLE_DEVICES empty."""
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import image
import moss
from protocol import Failure

RUNTIME = HERE
sys.path.insert(0, str(RUNTIME.parents[1]/"workspace"))
import studio_runner


def fixtures(model):
    canary = studio_runner._request(studio_runner._long_probe(model))["prompt"]
    return (canary, "端"*5461+"Z", "a!"*8192, "->"*8192, "<-"*8192)


class Limits(unittest.TestCase):
    def test_boundaries(self):
        for model, driver in (("image",image),("moss",moss)):
            req = studio_runner._request(studio_runner._long_probe(model))
            for text in fixtures(model):
                self.assertEqual(len(text.encode()),16384)
                values = driver.validate(dict(req,prompt=text))
                if model == "image":
                    self.assertTrue(values["prompt"] == text)
                else:
                    self.assertTrue(moss.packet(values)[20:] == text.encode())
                with self.assertRaisesRegex(Failure,"^prompt_too_long$"):
                    driver.validate(dict(req,prompt=text+"x"))
            for text in ("\ud800", "\0", "", 0):
                with self.assertRaisesRegex(Failure,"^invalid_request$"):
                    driver.validate(dict(req,prompt=text))
            for n in (8192,8193,16383):
                driver.validate(dict(req,prompt="a"*n))

    def test_qwen_processor(self):
        import torch
        from transformers import Qwen3VLProcessor, Qwen3VLConfig
        from diffusers import QwenImage21Pipeline
        from diffusers.models.transformers.transformer_qwenimage21 import QwenImage21Rope
        root = RUNTIME.parent/"models-private"/image.ROOT.name
        proc = Qwen3VLProcessor.from_pretrained(str(root/"processor"),local_files_only=True,
                                               trust_remote_code=False)
        cfg = Qwen3VLConfig.from_pretrained(str(root/"text_encoder"),local_files_only=True)
        class StandIn(torch.nn.Module):
            config = cfg
            model = SimpleNamespace(norm=torch.nn.Identity())
            def forward(self,input_ids,**kwargs):
                return SimpleNamespace(hidden_states=[input_ids.unsqueeze(-1)])
        dims = json.loads((root/"transformer/config.json").read_text())["axes_dims_rope"]
        rope = QwenImage21Rope(10000,dims)
        transformer = torch.nn.Module()
        transformer.pos_embed = rope
        pipe = QwenImage21Pipeline(None,None,StandIn(),proc,transformer)
        original = [f.clone() for f in rope.freqs]
        print("Qwen capacities",cfg.text_config.max_position_embeddings,proc.tokenizer.model_max_length)
        for i,text in enumerate(fixtures("image")):
            result = image.checked_embeddings(pipe,text,torch.device("cpu"))
            embed = result["prompt_embeds"]
            n = embed.shape[1]
            tokens = embed[0,:,0].tolist()
            decoded = proc.tokenizer.decode(tokens, skip_special_tokens=False,
                                            clean_up_tokenization_spaces=False)
            self.assertTrue(text in decoded)
            if i == 2:
                self.assertGreater(n,8192)
            # Reuse the actual precomputed-embedding branch of __call__.
            replay, _, _ = pipe.encode_prompt(prompt=None,image=None,device=torch.device("cpu"),**result)
            self.assertTrue(torch.equal(replay,embed))
            out = rope([(1,1,1)],torch.arange(n+1)==n,torch.device("cpu"))
            self.assertEqual(len(out),n+1)
            for dim,f,old in zip(dims,rope.freqs,original):
                self.assertTrue(torch.equal(old[-1024:],f[-1024:]))
                self.assertTrue(torch.equal(old[:8192],f[:8192]))
                self.assertTrue(torch.equal(f[n:n+1],rope.rope_params(torch.tensor([n]),dim,rope.theta)))
            print("Qwen case",i,"IDs",n+pipe._drop_idx,"conditioning",n,"intact")
        cfg.text_config.max_position_embeddings = 32
        with self.assertRaisesRegex(Failure,"^prompt_too_long$"):
            image.checked_embeddings(pipe,fixtures("image")[0],torch.device("cpu"))


if __name__=="__main__":
    if os.environ.get("CUDA_VISIBLE_DEVICES") != "":
        sys.exit("Mask GPUs for offline tests")
    unittest.main()

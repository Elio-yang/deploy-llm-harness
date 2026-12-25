"""Offline contract checks only. Never instantiate a model or use a real supervisor action."""
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
sys.path.append(str(HERE.parents[1]/"workspace"))
import studio_runner
import image, mistral
from protocol import Failure, identifier

REQUESTS = {
    "image": studio_runner._request({"model":"image","prompt":"synthetic"}),
    "mistral": studio_runner._request({"model":"mistral","messages":[{"role":"user","content":"synthetic"}],
                                        "effort":"low"}),
}


class Contract(unittest.TestCase):
    def test_preflight_only(self):
        for name in REQUESTS:
            stamp,digest=studio_runner._check(name,probe=True)
            self.assertEqual(stamp,HERE/(".verified-"+name))
            self.assertEqual(len(digest),64)

    def test_request(self):
        v = image.validate(REQUESTS["image"])
        self.assertEqual((v["width"],v["height"],v["num_inference_steps"]),(768,768,30))
        for e in ("low","high","max"):
            values=mistral.validate(dict(REQUESTS["mistral"],effort=e))
            self.assertEqual((values["max_tokens"],values["temperature"],values["effort"]),(4096,0.7,e))
        for v in REQUESTS.values():
            self.assertEqual(identifier(v["id"]),v["id"])

    def test_reject_bad_input(self):
        for bad in (dict(width=767), dict(seed=True), dict(steps=0), dict(prompt=""),dict(path="unknown")):
            self.assertRaises(Failure,image.validate,dict(REQUESTS["image"],**bad))
        for bad in (dict(effort="bogus"),dict(temperature=float("nan")),dict(max_tokens=0),
                    dict(messages=[dict(role="user",content=[{"type":"image"}])]),dict(extra=True)):
            self.assertRaises(Failure,mistral.validate,dict(REQUESTS["mistral"],**bad))

    def test_final(self):
        self.assertEqual(mistral.final_text("[THINK]example[/THINK]42"),"42")
        self.assertRaises(Failure,mistral.final_text,"[THINK]example")
        self.assertRaises(Failure,mistral.final_text,"[TOOL_CALLS]")

    def test_png(self):
        from PIL import Image
        with Image.new("RGBA",(768,768)) as sample:
            data=image.encode(sample,sample.size)
        raw=base64.b64decode(data["png_base64"],validate=True)
        self.assertTrue(raw.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(Image.open(io.BytesIO(raw)).size,(768,768))

    def test_clean_child_rejection(self):
        for name in REQUESTS:
            cmd=[str(HERE/(name+".sh"))]
            for raw in (b"",b"bad\n",b'{"id":"test"}\n',b'{"id":1,"id":2}\n'):
                proc=subprocess.run(cmd,input=raw,capture_output=True,timeout=8,env=studio_runner.ENV,cwd=HERE)
                self.assertEqual(proc.returncode,0)
                self.assertFalse(proc.stderr)
                if not raw:
                    self.assertFalse(proc.stdout)
                else:
                    self.assertEqual(len(proc.stdout.splitlines()),1)
                    self.assertEqual(json.loads(proc.stdout)["error"],"invalid_request")


if __name__=="__main__":
    unittest.main()

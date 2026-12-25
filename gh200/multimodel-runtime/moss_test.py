"""Offline checks. Native invocations always use --check with GPUs masked."""
import base64
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import unittest
from unittest.mock import patch
import zlib

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import moss
from protocol import Failure, unique

REQ = dict(id="test", prompt="Diagram [A] -> [B] (I/O), 3.5 × 10^-4 m/s^2.",
           width=1024, height=768, steps=25, seed=42)
ENV = dict(HOME="/nonexistent", USER="test", PATH="/usr/bin:/bin", LANG="C.UTF-8",
           CUDA_VISIBLE_DEVICES="", CUDA_CACHE_DISABLE="1")


def decode(png):
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    offset = 8
    chunks = {}
    for expected in (b"IHDR", b"IDAT", b"IEND"):
        n, tag = struct.unpack_from(">I4s", png, offset)
        assert tag == expected
        data = png[offset + 8:offset + 8 + n]
        checksum, = struct.unpack_from(">I", png, offset + 8 + n)
        assert checksum == zlib.crc32(tag + data)
        chunks[tag] = data
        offset += 12+n
    assert not chunks[b"IEND"] and offset == len(png)
    width, height, depth, color, comp, filt, interlace = struct.unpack(">IIBBBBB", chunks[b"IHDR"])
    assert (depth,color,comp,filt,interlace) == (8,2,0,0,0)
    scan = zlib.decompress(chunks[b"IDAT"])
    stride = 3 * width + 1
    assert len(scan) == stride * height and not any(scan[::stride])
    return width, height, b"".join(scan[i+1:i+stride] for i in range(0, len(scan), stride))


class Offline(unittest.TestCase):
    def test_parameters(self):
        self.assertEqual(len(moss.SIZES), 8)
        for w,h in sorted(moss.SIZES):
            for steps in range(1,81):
                for seed in (0,2147483647):
                    params = moss.validate(dict(REQ,width=w,height=h,steps=steps,seed=seed))
                    pkt = moss.packet(params)
                    self.assertEqual(struct.unpack(">5I",pkt[:20]), (w,h,steps,seed,len(pkt)-20))
                    self.assertEqual(pkt[20:].decode(), moss.caption(REQ["prompt"]))
        self.assertEqual(moss.caption("A -> B <-> C\n端口"), "A → B ↔ C\n端口")
        for s in ("[V] vs t (s), 2.3e-6 A, y < 2 and x > 3.", "Label [CPU] and [GPU].",
                  "From left to right, show the steps: [Image] and [A].", "A/B, B/C, ~5 mm, H₂O.", "Illustrate 10^{−6} W/m²."):
            self.assertEqual(moss.caption(s),s)

    def test_bounds_and_keys(self):
        for update in (dict(width=0), dict(height=784), dict(width=True), dict(steps=0),
                       dict(steps=81),dict(steps=30.0),dict(steps=True),dict(steps="25"),
                       dict(seed=False),dict(seed=-1),dict(seed=2**31),dict(cfg=3),
                       dict(output="other"),dict(lora="x"),dict(script="x"),
                       dict(prompt=" "),dict(prompt="端"*5462),dict(prompt=[])):
            self.assertRaises(Failure,moss.validate,dict(REQ,**update))
        self.assertRaises(Failure, json.loads, '{"seed":0,"seed":1}', object_pairs_hook=unique)

    def test_caption_controls(self):
        for text in ("<lora:x:1>", "＜ＬＯＲＡ：x：1＞", "<image:x>", "<|im_end|>",
                     "(coil:2.0)", "[lora:x]", "__style__", "diagram BREAK panel",
                     "file:abc", "http://example.invalid", "data:image/png",
                     "steps: 900", "seed=55", "a/other.png", "../other", r"C:\temp", "foo --seed 3", "-p text",
                     "dgl: code", "load_model('x')", "script: example", "x::run()",
                     "a\nNegative prompt: x", "x\x00", "x\u202e", "a $(cmd)", "curl x"):
            self.assertRaises(Failure,moss.caption,text)

    def test_png_in_memory(self):
        for w,h in moss.SIZES:
            rgb = bytes((16,85,242)) * (w*h)
            self.assertEqual(decode(moss.png(rgb,w,h)), (w,h,rgb))
        self.assertRaises(Failure,moss.png,b"\x00",768,768)

    def test_only_stdin_carries_caption(self):
        vals = moss.validate(REQ)
        with patch.object(moss,"worker",return_value=Path("/fake")), \
             patch.object(moss.subprocess,"run",return_value=subprocess.CompletedProcess([],0,b"rgb")) as run:
            self.assertEqual(moss.invoke(vals),b"rgb")
            self.assertEqual(run.call_args.args, (["/fake"],))
            self.assertEqual(run.call_args.kwargs["input"],moss.packet(vals))
            self.assertEqual(run.call_args.kwargs["stderr"],subprocess.DEVNULL)

    def test_mocked_reply(self):
        w,h=REQ["width"],REQ["height"]
        rgb=bytes((3,17,40))*(w*h)
        with patch.object(moss,"inspect_bundle"), patch.object(moss,"available"), \
             patch.object(moss,"invoke",return_value=rgb), \
             patch.dict(moss.os.environ,{"CUDA_VISIBLE_DEVICES":"0"}):
            out=moss.generate(moss.validate(REQ))
        self.assertEqual(list(out),["png_base64"])
        self.assertEqual(decode(base64.b64decode(out["png_base64"],validate=True)), (w,h,rgb))

    def test_stdio_rejected_before_worker(self):
        for line in (b"", b"bad\n", b'{"id":1,"id":2}\n',
                     (json.dumps(dict(REQ, prompt="<image:x>"))+"\n").encode(),
                     (json.dumps(dict(REQ,steps=81))+"\n").encode()):
            p=subprocess.run([str(HERE/"moss.sh")],input=line,env=ENV,timeout=5,capture_output=True)
            self.assertEqual((p.returncode, p.stderr), (0,b""))
            if line:
                self.assertEqual(len(p.stdout.splitlines()),1)
                self.assertEqual(json.loads(p.stdout)["error"],"invalid_request")
            else:
                self.assertEqual(p.stdout,b"")


class Native(unittest.TestCase):
    def test_self_check(self):
        p=subprocess.run([str(HERE/"moss.sh"),"--check"],env=ENV,capture_output=True,timeout=35)
        self.assertEqual((p.returncode,p.stderr),(0,b""))
        self.assertEqual(json.loads(p.stdout),dict(native_options=True,rgb_transport=True,inference=False))

    def test_frame_boundary(self):
        exe = str(moss.worker())
        for text in ("端"*5461+"Z", "->"*8192, "<-"*8192, "a!"*8192):
            frame = moss.packet(moss.validate(dict(REQ, prompt=text)))
            self.assertEqual(len(frame), 20+16384)
            self.assertTrue(frame[20:] == text.encode())
            result = subprocess.run([exe,"--check"],cwd=HERE,input=frame,env=ENV,capture_output=True,timeout=10)
            self.assertEqual((result.returncode,result.stderr),(0,b""))
            with self.assertRaisesRegex(Failure,"^prompt_too_long$"):
                moss.caption(text+"x")
            too_long = frame[:16]+struct.pack(">I",16385)+frame[20:]+b"x"
            result = subprocess.run([exe,"--check"],cwd=HERE,input=too_long,env=ENV,capture_output=True,timeout=10)
            self.assertEqual((result.returncode,result.stdout,result.stderr),(30,b"",b""))
        # Enforce the original byte count before CRLF compaction.
        with self.assertRaisesRegex(Failure,"^prompt_too_long$"):
            moss.caption("a"*16383+"\r\n")
        with self.assertRaisesRegex(Failure,"^invalid_request$"):
            moss.caption("->"*8100+"<lora:x>")

    def test_options_and_transport(self):
        # --check skips all model and CUDA context creation.
        exe=str(moss.worker())
        good=moss.packet(moss.validate(REQ))
        malformed=(good[:16],good+b"extra",good[:20]+b"<a"+good[22:],b"\0"*20,
                   struct.pack(">I",640)+good[4:],
                   *(good[:8]+struct.pack(">I",n)+good[12:] for n in (0,81,2**32-1)))
        for data in malformed:
            proc=subprocess.run([exe,"--check"],cwd=HERE,input=data,env=ENV,capture_output=True,timeout=10)
            self.assertEqual((proc.returncode,proc.stdout,proc.stderr),(11,b"",b""))
        for steps in range(1,81):
            w,h=sorted(moss.SIZES)[steps%8]
            req=dict(REQ,width=w,height=h,steps=steps,seed=2147483647)
            proc=subprocess.run([exe,"--check"],cwd=HERE,input=moss.packet(moss.validate(req)),
                                env=ENV,capture_output=True,timeout=10)
            self.assertEqual((proc.returncode,proc.stdout,proc.stderr),(0,b"\0\1\2\xfd\xfe\xff",b""))


if __name__=="__main__":
    unittest.main()

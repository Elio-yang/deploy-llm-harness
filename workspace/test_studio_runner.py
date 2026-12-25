"""Offline tests of the GPU supervisor. No real driver, tmux, GPU or SSH access."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, call

sys.path.insert(0,str(Path(__file__).resolve().parent))
import studio_runner as runner

TEXT={'model':'mistral','effort':'high','messages':[{'role':'user','content':'Sample'}]}


class Driver(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.folder=Path(work.name)
        for name,value in [('RUNTIME',self.folder),('_control',None),('_healthy',None),('_free',None),('_check',None)]:
            p=patch.object(runner,name,value) if value else patch.object(runner,name)
            p.start()
            self.addCleanup(p.stop)
        runner._check.return_value=(self.folder/'stamp','test')
        runner._control.return_value=True
        runner._healthy.side_effect=[False,False,True]
        runner._free.return_value=True

    def write(self,program):
        p=self.folder/'mistral.sh'
        p.write_text('#!/usr/bin/python3 -I\nimport sys,json,time\nreq=json.load(sys.stdin)\n'+program)
        p.chmod(0o700)

    def invoke(self,stopped=lambda:False):
        return runner._exclusive(TEXT,stopped)

    def assert_restored(self):
        self.assertEqual(runner._control.call_args_list,[call('stop'),call('start')])

    def test_options_are_validated_in_broker_and_passed_to_driver(self):
        import studio
        base=dict(model='image',prompt='A figure of the memory hierarchy')
        for ratio,resolution in studio.IMAGE_OPTIONS['aspects'].items():
            for steps in (20,30,40):
                for seed in (0,32,2147483647):
                    request=runner._request(studio._payload(dict(base,aspect=ratio,steps=steps,seed=seed)))
                    self.assertEqual([request['width'],request['height']],resolution)
                    self.assertEqual([request['steps'],request['seed']],[steps,seed])
        for invalid in [dict(steps=20.0),dict(steps=0),dict(steps=81),dict(seed=-1),dict(seed=True),
                        dict(seed='1'),dict(seed=2147483648),dict(seed=None),dict(height=1024),dict(sampler='a'),
                        dict(negative_prompt='private'),dict(prompt='')]:
            with self.assertRaises(ValueError):
                studio._payload({**base,**invalid})

    def test_ok(self):
        self.write("assert req['messages'][0]['content']=='Sample' and req['effort']=='high' and len(sys.argv)==1\n"
                   "print(json.dumps(dict(id=req['id'],text='ok')))")
        self.assertEqual(self.invoke(),{'text':'ok'})
        self.assert_restored()

    def test_image_presets(self):
        import studio
        payload={'model':'image','prompt':'Diagram of a red and a blue box'}
        for key,size in [(None,(768,768)),('1:1',(768,768)),('4:3',(1024,768)),('16:9',(1024,576))]:
            data=dict(payload,aspect=key) if key else payload
            request=runner._request(studio._payload(data))
            self.assertEqual((request['width'],request['height']),size)
        for value in ['8:1',None,[],1234]:
            with self.assertRaises(ValueError):
                studio._payload(dict(payload,aspect=value))

    def test_long_image_probe_round_trip(self):
        import studio
        for model in runner.IMAGE_ENGINES:
            data=runner._long_probe(model)
            self.assertEqual(len(data['prompt'].encode()),16384)
            request=runner._request(studio._payload(data))
            self.assertEqual(request['prompt'],data['prompt'])
            self.assertTrue(request['prompt'].endswith('“Output”.'))

    def test_moss_presets(self):
        import studio
        payload={'model':'moss','prompt':'A block diagram','seed':0}
        for aspect, size in studio.IMAGE_OPTIONS['moss']['aspects'].items():
            for steps in studio.IMAGE_OPTIONS['moss']['steps']:
                req=runner._request(studio._payload(dict(payload,aspect=aspect,steps=steps)))
                self.assertEqual([req['width'],req['height']],size)
                self.assertEqual((req['steps'],req['seed']),(steps,0))
                self.assertEqual(req['prompt'],payload['prompt'])
        self.assertEqual(runner._request(payload)['width'],1024)
        self.assertEqual(runner._request(dict(payload,model='image'))['width'],768)

    def test_custom_step_counts(self):
        import studio
        for key in runner.IMAGE_ENGINES:
            for steps in range(1,81):
                data=studio._payload(dict(model=key, prompt='Diagram', steps=steps))
                self.assertEqual(runner._request(data)['steps'],steps)
            for steps in (True,None,0,81,-2,2.5,'27'):
                with self.assertRaises(ValueError):
                    studio._payload(dict(model=key, prompt='Diagram', steps=steps))

    def test_refuses_busy(self):
        runner._control.return_value=False
        with self.assertRaises(runner.Unavailable):
            self.invoke()
        runner._control.assert_called_once_with('stop')

    def test_failure_cleanup(self):
        self.write("print(json.dumps(dict(id='other',text='incorrect'))) ")
        with self.assertRaises(runner.Unavailable):
            self.invoke()
        self.assert_restored()

    def test_abort_during_generation(self):
        self.write("time.sleep(60)")
        cancelled=iter([False,False,False,True])
        with self.assertRaises(runner.Unavailable):
            self.invoke(lambda:next(cancelled))
        self.assert_restored()

    def test_cancel_before_start(self):
        with self.assertRaises(runner.Unavailable):
            self.invoke(lambda:True)
        runner._control.assert_not_called()

    def test_fails_closed_without_gpu(self):
        runner._free.side_effect=[False,True]
        with patch.object(runner,'_wait_for',side_effect=[False,True,True]):
            with self.assertRaises(runner.Unavailable):
                self.invoke()
        self.assert_restored()

    def test_no_ready_stamp_on_failed_test(self):
        self.write("print(json.dumps(dict(id=req['id'],text='99')))")
        with self.assertRaises(runner.Unavailable):
            runner._exclusive(TEXT,lambda:False,True)
        self.assert_restored()
        self.assertFalse((self.folder/'stamp').exists())


if __name__=='__main__':
    unittest.main()

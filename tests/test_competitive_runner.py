import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import subprocess
import competitive_plan as p
import competitive_runner as r


class RunnerTests(unittest.TestCase):
    def test_schedule_preserves_matrix_and_core_repetitions(self):
        rows=r.schedule(p.compile_plan())
        self.assertEqual(len(rows),32)
        self.assertEqual(sum(len(s['trials']) for s in rows),64)
        self.assertEqual(sum(s['budget_seconds'] for s in rows),5280)
        for s in rows:
            self.assertLessEqual(sum(t['slot_seconds'] for t in s['trials']),s['budget_seconds'])
            if s['scenario'] in ('B01','B06','B08') or s['disposition']=='NOT_EQUIVALENT':
                self.assertEqual(s['trials'],[])
            if s['scenario']=='B07':
                self.assertEqual([t['rate'] for t in s['trials']],[100]*3+[500]*3+[1000]*3)
        self.assertEqual(len({t['id'] for s in rows for t in s['trials']}),64)

    def test_complete_simulated_schedule_is_never_a_benchmark(self):
        with tempfile.TemporaryDirectory() as d:
            out=Path(d)/'run'
            def synthetic(spec,deadline,path):
                path.write_bytes(r.encoded(spec))
                return 'COMPLETED',0
            with patch.object(r,'child',side_effect=synthetic) as child:
                result=r.rehearse(out)
            self.assertEqual(child.call_count,64)
            self.assertEqual(result['status'],'REHEARSAL_COMPLETE_WITH_BLOCKERS')
            self.assertFalse(result['ranked_ready'])
            self.assertEqual(result['actual_workloads_executed'],0)
            self.assertEqual(result['competitive_admission'],'HOLD')
            self.assertEqual(result['cap_seconds'],7200)
            trials=[t for s in result['stages'] for t in s['trials']]
            self.assertEqual(len(trials),64)
            self.assertTrue(all(t['state']=='REHEARSED' for t in trials))
            self.assertEqual(len(list(out.glob('*.json'))),65)
            self.assertEqual(json.loads((out/'campaign.json').read_text()),result)
            with self.assertRaises(FileExistsError): r.rehearse(out)

    def test_failure_retained_and_later_trials_not_run(self):
        with tempfile.TemporaryDirectory() as d:
            out=Path(d)/'run'
            def fail(spec,deadline,path):
                path.write_text('bad receipt')
                return 'FAIL',7
            with patch.object(r,'child',side_effect=fail) as child:
                result=r.rehearse(out)
            self.assertEqual(child.call_count,1)
            self.assertEqual(result['status'],'REHEARSAL_INCOMPLETE')
            trials=[t for s in result['stages'] for t in s['trials']]
            self.assertEqual(trials[0]['state'],'FAIL')
            self.assertEqual(trials[0]['exit_code'],7)
            self.assertIn('sha256',trials[0]['evidence'])
            self.assertTrue(all(t['state']=='NOT_RUN' for t in trials[1:]))

    def test_success_exit_without_exact_receipt_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            out=Path(d)/'run'
            with patch.object(r,'child',return_value=('COMPLETED',0)) as child:
                result=r.rehearse(out)
            self.assertEqual(child.call_count,1)
            self.assertEqual(result['status'],'REHEARSAL_INCOMPLETE')
            self.assertEqual(next(t for s in result['stages'] for t in s['trials'])['state'],'INVALID_EVIDENCE')

    def test_expired_global_deadline_never_starts_child(self):
        with tempfile.TemporaryDirectory() as d:
            with patch.object(r,'REHEARSAL_CAP',0),patch.object(r,'child') as child:
                result=r.rehearse(Path(d)/'run')
            child.assert_not_called()
            self.assertEqual(result['status'],'REHEARSAL_INCOMPLETE')
            self.assertTrue(all(t['state']=='NOT_RUN' for s in result['stages'] for t in s['trials']))

    def test_child_timeout_kills_process_group(self):
        from unittest.mock import MagicMock
        proc=MagicMock(pid=123)
        proc.wait.side_effect=[subprocess.TimeoutExpired('worker',1),-9]
        with tempfile.TemporaryDirectory() as d,patch.object(r.subprocess,'Popen',return_value=proc),patch.object(r.os,'killpg') as kill:
            state,rc=r.child({'id':'x'},r.time.monotonic()+5,Path(d)/'raw.json')
        self.assertEqual((state,rc),('TIMEOUT',None))
        kill.assert_called_once_with(123,r.signal.SIGKILL)
        self.assertEqual(proc.wait.call_count,2)

    def test_plan_tampering_refused(self):
        plan=p.compile_plan()
        plan['stages'][0]['budget_seconds']+=1
        with self.assertRaises(ValueError): r.schedule(plan)

    def test_actual_fixed_worker_receipt(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'raw.json'
            spec={'kind':'SYNTHETIC_CONTROL_RECEIPT','workload_executed':False}
            self.assertEqual(r.child(spec,r.time.monotonic()+15,path),('COMPLETED',0))
            evidence,valid=r.inspect_raw(path,spec)
            self.assertTrue(valid)
            self.assertIn('sha256',evidence)

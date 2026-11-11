import tempfile
from pathlib import Path
import time
import unittest

from okami_control.history import CleaningHistory


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory()
        self.path=Path(self.directory.name)/'history.sqlite3'
        self.history=CleaningHistory(self.path)
        self.snapshot={'source':'live','map':{'width':4,'height':4,'cells_base64':'fixture'},
            'navigation':{'points':[[1,1],[2,2]],'position':[2,2]},
            'trajectory':{'points':[(0,0),(1,1)]},'trajectory_points':2,
            'last_map_at':time.time(),'version':'fixture','frames':5}

    def tearDown(self):
        self.history.close();self.directory.cleanup()

    def observe(self,state,snapshot=None):
        self.history.observe({'telemetry':{'available':True,'initialized':True,'work_status':state}},snapshot or self.snapshot)

    def test_pause_and_resume_keep_one_run_and_return_finishes_it(self):
        self.observe('Standby');self.observe('AutoClean');self.observe('Pause');self.observe('AutoClean');self.observe('BackCharging')
        runs=self.history.list()
        self.assertEqual(len(runs),1);self.assertEqual(runs[0]['status'],'finished');self.assertFalse(runs[0]['partial'])
        self.assertEqual(self.history.get(runs[0]['id'])['navigation']['points'],[[1,1],[2,2]])

    def test_starting_mid_clean_is_labelled_partial_and_survives_restart(self):
        self.observe('AutoClean');identifier=self.history.list()[0]['id']
        self.assertTrue(self.history.list()[0]['partial'])
        self.history.close();self.history=CleaningHistory(self.path)
        self.assertEqual(self.history.list()[0]['status'],'interrupted')
        self.assertEqual(self.history.get(identifier)['source'],'history')

    def test_saved_capture_is_not_mislabelled_as_a_live_run(self):
        self.observe('AutoClean',{**self.snapshot,'source':'saved_capture'})
        self.assertEqual(self.history.list(),[])

    def test_route_reset_archives_previous_payload_separately(self):
        self.observe('AutoClean')
        changed={**self.snapshot,'trajectory':{'points':[(5,5)]},'trajectory_points':1,
                 'navigation':{'points':[[6,6]],'position':[6,6]}}
        self.observe('AutoClean',changed)
        runs=self.history.list();self.assertEqual(len(runs),2)
        self.assertEqual({run['status'] for run in runs},{'recording','route_reset'})


if __name__=='__main__':unittest.main()

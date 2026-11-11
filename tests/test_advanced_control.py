import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

from okami_control.commands import validate, argument
from okami_control.geometry import protocol_point, protocol_to_raster
from okami_control.ledger import CommandLedger
from okami_control.map_stream import MapStream


class ParameterTests(unittest.TestCase):
    def test_levels_have_separate_fields_and_whitelists(self):
        self.assertEqual(argument('fan', validate('fan', {'level':'strong'})), 'Strong')
        self.assertEqual(argument('water', validate('water', {'level':'max'})), 'Max')
        for action, parameters in [('fan',{'level':'max'}),('water',{'level':'strong'}),('clean',{'level':'normal'})]:
            with self.assertRaises(ValueError): validate(action, parameters)

    def test_points_are_bounded_integer_pairs_and_zone_count_is_limited(self):
        for points in [[[True,0]], [[0,32768]], [[0,float('nan')]], [[0]], []]:
            with self.assertRaises(ValueError):validate('goto', {'map_version':'fixture','points':points})
        with self.assertRaises(ValueError):validate('forbidden',{'map_version':'fixture','points':[[0,0]]*64})
        self.assertEqual(argument('forbidden',validate('forbidden',{'map_version':'fixture','points':[]})), '')
        points = [[0,0],[7,7],[8,8],[15,15]]
        self.assertEqual(argument('zone',validate('zone',{'map_version':'fixture','points':points})), '0,0,7,7,8,8,15,15')
        for bad in (points[:-1], [[0,0],[7,7]] * 6):
            with self.assertRaises(ValueError): validate('zone',{'map_version':'fixture','points':bad})

    def test_pixel_protocol_inverse_accounts_for_the_command_y_sign(self):
        metadata = (73,82,72,59,230,164)
        self.assertEqual(protocol_point(metadata,(91,48)),[20,-10])
        self.assertEqual(protocol_to_raster(metadata,[20,-10]),(91,48))


class ParameterLedgerTests(unittest.TestCase):
    def test_legacy_database_is_migrated_without_replaying_pending_commands(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'commands.sqlite3'
            database=sqlite3.connect(path)
            database.execute('CREATE TABLE commands (id TEXT PRIMARY KEY, action TEXT NOT NULL, status TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL, detail TEXT NOT NULL)')
            database.execute("INSERT INTO commands VALUES ('old','clean','sending',1,1,'{}')")
            database.commit(); database.close()
            ledger=CommandLedger(path)
            self.assertEqual(ledger.get('old')['parameters'],{})
            self.assertEqual(ledger.get('old')['status'],'unknown')
            ledger.close()

    def test_same_request_id_cannot_change_a_level_or_coordinates(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger=CommandLedger(Path(directory)/'commands.sqlite3')
            ledger.create('id','fan',{'level':'strong'})
            with self.assertRaises(ValueError):ledger.create('id','fan',{'level':'quiet'})
            ledger.close()


class SpatialGuardsTests(unittest.TestCase):
    def setUp(self):
        self.stream=MapStream('fixture')
        self.stream.set_firmware_compatibility(True)
        self.stream.info['connection']='connected'
        self.frame={'kind':'map','metadata_i32':(0,0,10,10,20,20),'cells_with_padding':bytes([255]*400)}
        self.stream.store_frame(self.frame,time.time(),'live')

    def parameters(self, points):
        return {'map_version':self.stream.snapshot()['map']['frame_id'],'points':points}

    def test_raster_updates_keep_frame_identity_but_origin_change_invalidates_selection(self):
        parameters=self.parameters([[0,0]])
        self.stream.store_frame({**self.frame,'cells_with_padding':bytes([254]*400)},time.time(),'live')
        self.stream.validate_command('goto',parameters)
        self.stream.store_frame({**self.frame,'metadata_i32':(0,0,11,10,20,20)},time.time(),'live')
        with self.assertRaises(ValueError):self.stream.validate_command('goto',parameters)

    def test_targets_near_obstacles_and_outside_raster_are_rejected(self):
        cells=bytearray(self.frame['cells_with_padding']);cells[9*20+9]=64
        self.stream.store_frame({**self.frame,'cells_with_padding':cells},time.time(),'live')
        with self.assertRaises(ValueError):self.stream.validate_command('goto',self.parameters([[0,0]]))
        with self.assertRaises(ValueError):self.stream.validate_command('zone',self.parameters([[100,100],[110,110]]))

    def test_stale_map_and_tiny_zones_are_rejected(self):
        with self.assertRaises(ValueError):self.stream.validate_command('zone',self.parameters([[0,0],[1,1]]))
        with self.assertRaises(ValueError):self.stream.validate_command('zone',self.parameters([[0,0],[6,6],[0,0],[1,1]]))
        self.stream.info['last_frame_at']=time.time()-7
        with self.assertRaises(ValueError):self.stream.validate_command('goto',self.parameters([[0,0]]))

    def test_goto_preserves_old_path_without_connecting_it_to_new_path(self):
        self.stream.store_frame({'kind':'traj','points':[(0.,0.),(1.,1.)]},time.time(),'live')
        self.stream.preserve_trajectory()
        self.stream.store_frame({'kind':'traj','points':[(3.,3.)]},time.time(),'live')
        nav=self.stream.snapshot(True)['navigation']
        self.assertEqual(nav['points'],[(9.,9.),(8.,8.),None,(6.,6.)])
        self.assertEqual(nav['position'],(6.,6.))
        self.stream.clear_preserved_trajectories()
        self.assertEqual(self.stream.snapshot(True)['navigation']['points'],[(6.,6.)])


if __name__=='__main__':unittest.main()

from __future__ import annotations

import io
import json
import struct
import unittest
from pathlib import Path

from okami_local.maps import decode_frame, iter_frames, summary

FIXTURES = json.loads((Path(__file__).parent / 'fixtures/map-serializer-fixtures.json').read_text())


def packet(kind, index=0):
    return bytes.fromhex(FIXTURES['packets'][kind][index])


class FragmentedFile(io.BytesIO):
    def read(self, size=-1):
        return super().read(min(size, 3))


class MapDecoderTests(unittest.TestCase):
    """Fixtures are independent output from the firmware's ARM machine code."""

    def test_map_metadata_padding_and_following_scalar(self):
        frames = list(iter_frames(io.BytesIO(packet('map') + packet('map', 1))))
        self.assertEqual(frames[0]['metadata_i32'], (1, -2, 3, 1, 3, 2))
        self.assertEqual(frames[0]['cells_with_padding'], bytes([0, 1, 127, 128, 254, 255, 0, 0]))
        self.assertEqual(frames[1]['value'], 42)

    def test_trajectory_float_pairs(self):
        self.assertEqual(decode_frame(packet('traj'))['points'], [(1., -2.), (3., 4.)])

    def test_clean_line_groups_preserve_empty_group(self):
        groups = decode_frame(packet('cp'))['groups']
        self.assertEqual(groups, [[(1., -2., 3., 4.)], [], [(0., 1., 2., 3.), (-1., 0., -2., 1.)]])

    def test_fragmented_reads_and_combined_packets(self):
        frames = list(iter_frames(FragmentedFile(packet('traj') + packet('cp'))))
        self.assertEqual([f['kind'] for f in frames], ['traj', 'cp'])

    def test_corruption_and_missing_data_are_rejected(self):
        corrupt = bytearray(packet('traj'))
        corrupt[12] ^= 1
        for data in [corrupt, packet('traj')[:-1], b'junk' + packet('traj')]:
            with self.subTest(data=bytes(data).hex()):
                with self.assertRaises(ValueError):
                    list(iter_frames(io.BytesIO(data)))

    def test_oversized_length_is_rejected_before_body_read(self):
        data = b'hosltraj' + struct.pack('<I', 0xfffffffc)
        with self.assertRaisesRegex(ValueError, 'Declared frame size'):
            list(iter_frames(io.BytesIO(data)))

    def test_inconsistent_group_count_is_rejected(self):
        data = bytearray(packet('cp'))
        struct.pack_into('<I', data, 12, 0x40000000)
        struct.pack_into('<I', data, len(data) - 4, sum(data[:-4]))
        with self.assertRaisesRegex(ValueError, 'group count'):
            decode_frame(data)

    def test_summary_can_be_serialized_without_large_payload(self):
        result = summary(decode_frame(packet('map')))
        self.assertEqual(result['cell_bytes_including_padding'], 8)
        self.assertNotIn('cells_with_padding', result)
        json.dumps(result)


if __name__ == '__main__':
    unittest.main()

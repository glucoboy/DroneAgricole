"""Régressions en mémoire pour la partition BRep, dans le Python FreeCAD."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
import unittest

import numpy as np

from . import native_occupancy as occ


def problem():
    return {"scene": {"domain_box_mm": {"value": [[-2] * 3, [14] * 3]}},
            "cable_parameters": {"outer_diameter_mm": {"value": 2.4},
                                 "obstacle_clearance_mm": {"value": 0.1}},
            "scenarios": [{}], "constraints": {"distance_tolerance_mm": {"value": 1e-6}}}


class NativeOccupancy(unittest.TestCase):
    def test_material_cavity_and_separate_solid_are_distinguished(self):
        part = occ.native.Part
        vector = occ.native.vector
        outer = part.makeBox(12, 12, 12)
        void = part.makeBox(6, 6, 6, vector((3, 3, 3)))
        insert = part.makeBox(2, 2, 2, vector((3.5, 3.5, 3.5)))
        compound = part.makeCompound([outer.cut(void), insert])
        points = {"matter": (1.25, 6.25, 6.25), "cavity": (7.25, 6.25, 6.25),
                  "insert": (4.25, 4.25, 4.25), "outside": (-1.25, 6.25, 6.25),
                  "uncertain": (2.99, 6.25, 6.25)}
        queries = [{"id": name, "a_mm": point, "b_mm": None} for name, point in points.items()]
        root = Path(".runtime/v4/m0-bis")
        root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="test-native-occupancy-", dir=root) as folder:
            output = Path(folder)
            archive = output / "input.npz"
            vertices, triangles = compound.tessellate(0.1)
            # Retirer une face triangulée rend le maillage ouvert. La partition
            # reste gouvernée par les coques fermées du BRep vérifié.
            np.savez_compressed(archive, synthetic_vertices=np.asarray([tuple(v) for v in vertices], dtype=np.float32),
                                synthetic_triangles=np.asarray(triangles[1:], dtype=np.int32))
            evidence = occ.measure_occupancy(problem(), {"mesh": "synthetic"}, compound, archive, output,
                                             perf_counter(), queries)
            json.dumps(evidence, allow_nan=False)
            with np.load(output / evidence["partition"]["archive"], allow_pickle=False) as proof:
                self.assertEqual(proof["potential"].shape, tuple(evidence["partition"]["shape_xyz"]))
                self.assertTrue(np.all(~proof["inside"] | proof["potential"]))
            previous = evidence["reexports"][0]
            replay = output / "replay"
            replay.mkdir()
            with self.assertRaisesRegex(ValueError, "Empreinte du réexport précédent différente"):
                occ.reuse_shell_export(compound.Solids, 0.05, replay, output / previous["archive"], "0" * 64,
                                       perf_counter())
            reused = occ.reuse_shell_export(compound.Solids, 0.05, replay, output / previous["archive"],
                                             previous["archive_sha256"], perf_counter())
            self.assertEqual(reused["shells"][0]["float32"], previous["shells"][0]["float32"])
        measured = {row["group"]: row for row in evidence["comparison"]}
        self.assertGreater(evidence["original"]["bad_edges"], 0)
        self.assertEqual([len(solid["shells"]) for solid in evidence["native_solids"]], [2, 1])
        for key in ("matter", "insert"):
            self.assertEqual(measured[key]["partition_occupancy"], "inside")
            self.assertEqual(measured[key]["partition_upper_mm"], 0)
        for key in ("cavity", "outside"):
            self.assertEqual(measured[key]["partition_occupancy"], "outside")
            self.assertGreater(measured[key]["partition_lower_mm"], 0)
        self.assertEqual(measured["uncertain"]["partition_occupancy"], "unknown_boundary")
        self.assertTrue(all(row["bounds_and_occupation_consistent"] for row in measured.values()))

    def test_open_native_shell_produces_no_occupancy_proof(self):
        part = occ.native.Part
        shell = part.makeShell(part.makeBox(2, 2, 2).Faces[:-1])
        with self.assertRaisesRegex(ValueError, "Solide ou coque BRep non admis"):
            occ.measure_occupancy(problem(), {"mesh": "open"}, shell, None, None, perf_counter())


if __name__ == "__main__":
    unittest.main()

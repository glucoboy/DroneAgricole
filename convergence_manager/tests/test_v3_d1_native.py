"""Exécuter avec le Python FreeCAD provisionné pour les contrôles D.1."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from convergence_manager.native.v3_d1_cartographer import inspect_collision, native


class TestCartographerSupportBoundaries(unittest.TestCase):
    def setUp(self):
        box, vector = native.Part.makeBox, native.App.Vector
        self.shapes = {
            'support': box(4, 4, 4, vector(-22, 48.75, 39)),
            'carrier': box(10, 10, 2.8, vector(-25, 45, 36.2)),
            'isolator': box(10, 4, 1.2, vector(-25, 44.75, 39)),
            'neighbor': box(2, 2, 2, vector(-12, 49, 40)),
        }
        self.support = {'carrier_solid_occurrence': 'carrier', 'expected_carrier_contact_area_mm2': 16,
                        'isolator_solid_occurrence': 'isolator', 'expected_isolator_contact_area_mm2': 4.8}
        self.domain = {'native_feasibility_probe': {'critical_neighbors': {}, 'closest_other_occurrence': 'neighbor',
                                                     'min_other_distance_mm': 6}}

    def inspect(self):
        return inspect_collision(self.shapes, 'support', self.support, self.domain)

    def test_two_design_contacts_have_zero_volume(self):
        evidence = self.inspect()
        self.assertEqual(evidence['positive_overlap_count'], 0)
        self.assertEqual(evidence['exact_pairs'], 2)
        self.assertEqual(evidence['observed_protected_distances_mm'], {'neighbor': 6.0})
        for key, expected_area in (('carrier', 16), ('isolator', 4.8)):
            contact = evidence['observed_pairs'][key]
            self.assertAlmostEqual(contact['contact_area_mm2'], expected_area)
            self.assertEqual(contact['intersection_volume_mm3'], 0)

    def test_positive_intersection_refused_even_for_design_contact(self):
        self.shapes['support'].translate(native.App.Vector(0, -0.25, 0))
        self.assertAlmostEqual(self.shapes['support'].common(self.shapes['isolator']).Volume, 1.2)
        with self.assertRaisesRegex(ValueError, 'COLLISION_FORBIDDEN: isolator'):
            self.inspect()

    def test_absent_required_solid_refused(self):
        del self.shapes['isolator']
        with self.assertRaisesRegex(ValueError, 'NATIVE_COMPONENT_ABSENT: contacts'):
            self.inspect()

    def test_undeclared_contact_refused(self):
        self.shapes['neighbor'].translate(native.App.Vector(-6, 0, 0))
        with self.assertRaisesRegex(ValueError, 'CONTACT_FORBIDDEN: neighbor'):
            self.inspect()


if __name__ == '__main__':
    unittest.main(verbosity=2)

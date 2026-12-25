import unittest
from engine.regression import canonical_test_node, _passing_nodes

class NodeIdentityTests(unittest.TestCase):
    def test_exact_pytest_and_junit_identity(self):
        self.assertEqual(canonical_test_node('tests/test_foundation.py::test_provision'),
                         'tests.test_foundation::test_provision')
        self.assertEqual(canonical_test_node('tests/sub/test_mod.py::TestClass::test_a[x::y]'),
                         'tests.sub.test_mod.TestClass::test_a[x::y]')
        self.assertEqual(canonical_test_node('tests.test_foundation::test_provision'),
                         'tests.test_foundation::test_provision')
        for node in ('../tests/test_foundation.py::test_provision','tests/../test_foundation.py::test_provision',
                     '/tests/test_foundation.py::test_provision','tests/other.py::test_provision'):
            self.assertNotEqual(canonical_test_node(node),'tests.test_foundation::test_provision')
        self.assertNotEqual(canonical_test_node('tests/test_foundation.py::test_provision[x]'),
                            'tests.test_foundation::test_provision')
    def test_missing_or_nonpassing_junit_is_not_equivalent(self):
        xml=b'<testsuite tests="1"><testcase classname="tests.other" name="test_provision"/></testsuite>'
        self.assertNotIn(canonical_test_node('tests/test_foundation.py::test_provision'),_passing_nodes(xml))
        for xml in (b'<testsuite tests="1"><testcase classname="tests.test_foundation" name="test_provision"><skipped/></testcase></testsuite>',
                    b'<testsuite tests="2"><testcase classname="tests.test_foundation" name="test_provision"/><testcase classname="tests.test_foundation" name="test_provision"/></testsuite>'):
            with self.assertRaises(ValueError):_passing_nodes(xml)

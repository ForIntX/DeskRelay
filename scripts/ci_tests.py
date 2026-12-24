"""Run the full suite and export test IDs and outcomes without tracebacks or user data."""

import sys
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

report = ET.Element("testsuite", name="DeskRelay")


class Report(unittest.TextTestResult):
    def startTest(self, test):
        super().startTest(test)
        module, _, name = test.id().rpartition(".")
        self.case = ET.SubElement(report, "testcase", classname=module, name=name)

    def addFailure(self, test, err):
        super().addFailure(test, err)
        ET.SubElement(self.case, "failure", type=err[0].__name__)

    def addError(self, test, err):
        super().addError(test, err)
        ET.SubElement(self.case, "error", type=err[0].__name__)

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        ET.SubElement(self.case, "skipped")

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err:
            ET.SubElement(self.case, "failure", type=err[0].__name__)


if __name__ == "__main__":
    tests = unittest.defaultTestLoader.discover("tests")
    result = unittest.TextTestRunner(verbosity=2, resultclass=Report).run(tests)
    report.attrib.update(
        tests=str(result.testsRun),
        errors=str(len(result.errors)),
        failures=str(len(result.failures)),
        skipped=str(len(result.skipped)),
    )
    ET.ElementTree(report).write(Path("test-report.xml"), encoding="utf-8", xml_declaration=True)
    sys.exit(
        int(
            not result.wasSuccessful()
            or not result.testsRun
            or (sys.platform == "win32" and bool(result.skipped))
        )
    )

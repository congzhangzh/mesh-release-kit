"""tfam's `max_timeout` setting: a lost ConnectTo peer is redialled at least once a minute
and the plan's restart line when only the binary changes."""
import unittest

import test_tfam_knobs as K
import tfam  # noqa: E402


def fam_with(line: str):
    return tfam.parse_family("t.family", K.BASE.replace("first = lab1", "first = lab1\n" + line))


class MaxTimeout(unittest.TestCase):
    def test_written_into_every_tinc_conf(self) -> None:
        fam, errors = fam_with("max_timeout = 60")
        self.assertEqual(errors, [])
        files = tfam.render(fam, K.keys(fam), None)
        for host in fam.hosts:
            self.assertIn("MaxTimeout = 60\n", K.text(files, host.name, "tinc.conf"), host.name)

    def test_unset_writes_nothing(self) -> None:
        fam, errors = fam_with("")
        self.assertEqual(errors, [])
        files = tfam.render(fam, K.keys(fam), None)
        for host in fam.hosts:
            self.assertNotIn("MaxTimeout", K.text(files, host.name, "tinc.conf"), host.name)

    def test_out_of_range_refused(self) -> None:
        for bad in ("5", "901"):
            _, errors = fam_with(f"max_timeout = {bad}")
            self.assertTrue(any("max_timeout" in e for e in errors), (bad, errors))
        _, errors = fam_with("max_timeout = 0")
        self.assertEqual(errors, [])


class LogLevel(unittest.TestCase):
    def test_written_and_bounded(self) -> None:
        fam, errors = fam_with("log_level = 2")
        self.assertEqual(errors, [])
        files = tfam.render(fam, K.keys(fam), None)
        for host in fam.hosts:
            self.assertIn("LogLevel = 2\n", K.text(files, host.name, "tinc.conf"), host.name)
        _, errors = fam_with("log_level = 6")
        self.assertTrue(any("log_level" in e for e in errors), errors)


if __name__ == "__main__":
    unittest.main()

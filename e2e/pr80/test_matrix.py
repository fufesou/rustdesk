"""Verify that a passing result belongs to the configured run and peers."""

from copy import deepcopy
from dataclasses import asdict
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from inputs import BRIDGE_FILES, SOURCES, peer_input, sha256
from matrix import PROTOCOL_FIXTURE, acceptance, extension_matrix, first_phase, package_versions
from permission_evidence import forbidden_raster_errors
from windows_evidence import WIN32_XOR_EVIDENCE, WIN32_XOR_SESSION_EVIDENCE


class AcceptanceTest(unittest.TestCase):
    def setUp(self):
        self.test_commit = "test-branch-commit"
        self.case = asdict(next(iter(first_phase())))
        self.packages = {"pr": {"source": SOURCES["pr"], "sha256": "verified-digest"}}
        self.cursor = {"native": {"size": [32, 32]}}
        self.row = {**self.case, "status": "passed", "test_commit": self.test_commit, "packages": self.packages,
                    "assertions": {"first": self.cursor}}

    def result(self, **changes):
        with TemporaryDirectory() as directory:
            shard = Path(directory) / "x11-cold-100-100"
            shard.mkdir()
            (shard / "results.json").write_text(json.dumps([{**self.row, **changes}]))
            report, _ = acceptance(Path(directory), test_commit=self.test_commit, packages=self.packages)
        return next(row for row in report if row["id"] == changes.get("id", self.case["id"]))

    def test_matching_result_passes(self):
        self.assertEqual(self.result()["status"], "passed")

    def test_passing_result_requires_assertions(self):
        self.row.pop("assertions")
        for changes in ({}, {"assertions": {}}, {"assertions": {"first": {}}}):
            with self.subTest(changes=changes):
                result = self.result(**changes)
                self.assertEqual(result["status"], "failed")
                self.assertIn("assertion evidence", result["reason"])

    def test_zoom_requires_every_stage(self):
        case = next(asdict(case) for case in first_phase() if case.suite == "zoom")
        evidence = dict.fromkeys(("off-large", "off-small", "on-small", "on-large", "off-again"), self.cursor)
        self.assertEqual(self.result(**case, assertions=evidence)["status"], "passed")
        evidence.pop("off-again")
        self.assertIn("off-again", self.result(**case, assertions=evidence).get("reason", ""))

    def test_live_resolution_requires_the_requested_modes_on_one_connection(self):
        case = next(asdict(case) for case in first_phase() if case.suite == "resolution")
        def stage(size, ratio):
            return {"output": size, "video_scale": [ratio, ratio],
                    "native": {"size": [32, 32], "hotspot": [7, 4]},
                    "input": [{"event": "press"}, {"event": "release"}]}
        proof = {"wide": stage([1920, 1080], 0.42), "compact": stage([1280, 960], 0.64),
                 "restored": stage([1920, 1080], 0.42), "same_connection": True}
        self.assertEqual(self.result(**case, assertions=proof)["status"], "passed")
        for updates in ({"compact": proof["wide"]}, {"same_connection": False}):
            self.assertEqual(self.result(**case, assertions={**proof, **updates})["status"], "failed")

    def test_custom_overflow_requires_both_axes_and_matching_rendered_hotspots(self):
        cases = [case for case in first_phase() if case.suite.startswith("overflow-")]
        self.assertEqual({(case.suite, case.view) for case in cases},
                         {(f"overflow-{renderer}", view) for renderer in ("texture", "software")
                          for view in ("custom150", "custom200")})
        case = asdict(next(case for case in cases if case.suite == "overflow-texture" and case.view == "custom150"))
        points = [{**point, "video_scale": [1.5, 1.5]} for point in self.overlay_result()[1]["live"]["shown-zoom-on"]]
        proof = {"renderer": "texture", "before": [414, 403], "shifted": [194, 203], "after": [474, 203],
                 "scrolled": points, "recentred": points, "vertical": points}
        self.assertEqual(self.result(**case, assertions=proof)["status"], "passed")
        for update in ({"renderer": "software"}, {"shifted": [194, 403]}, {"after": [474, 403]}, {"vertical": []},
                       {"scrolled": [{**points[0], "video_scale": [1, 1]}, points[1]]},
                       {"recentred": [points[0], {**points[1], "measured_hotspot": [750, 463]}]}):
            self.assertEqual(self.result(**case, assertions={**proof, **update})["status"], "failed")

    def test_overlay_requires_every_live_stage(self):
        case, evidence = self.overlay_result()
        live = evidence["live"]
        shown, hidden = live["shown-zoom-on"], live["hidden"]
        self.assertEqual(self.result(**case, assertions=evidence)["status"], "passed")
        for measurements in ([None], [None, None], shown[:1], [shown[0], shown[0]], hidden,
                             [shown[0], {**shown[1], "measured_hotspot": [800, 500]}],
                             [shown[0], {**shown[1], "measured_hotspot": [float("nan"), 463]}]):
            with self.subTest(measurements=measurements):
                invalid = {**evidence, "live": {**live, "shown-zoom-on": measurements}}
                result = self.result(**case, assertions=invalid)
                self.assertEqual(result["status"], "failed")
                self.assertIn("shown-zoom-on", result["reason"])
        live.pop("hidden-again")
        self.assertIn("hidden-again", self.result(**case, assertions=evidence).get("reason", ""))

    def overlay_result(self):
        case = next(asdict(case) for case in first_phase() if case.suite == "overlay")
        targets = ([334, 291], [739, 463])
        hidden = [{"visible": False, "host_target": target} for target in targets]
        shown = [{"visible": True, "host_target": target,
                  "expected_hotspot": target, "measured_hotspot": target} for target in targets]
        live = {"hidden": hidden, "shown-zoom-off": shown, "shown-zoom-on": shown,
                "shown-zoom-off-again": shown, "hidden-again": hidden}
        states = [{"state": name, "small": points, "expanded": points} for name, points in
                  (("show-0-zoom-0", hidden), ("show-0-zoom-1", hidden),
                   ("show-1-zoom-0", shown), ("show-1-zoom-1", shown))]
        overflow = {f"{renderer}-{style}": {"renderer": renderer, "scrolled": shown, "recentred": shown}
                    for renderer in ("texture", "software") for style in ("scrollbar", "scrolledge")}
        return case, {"states": states, "overflow": overflow, "live": live}

    def test_overlay_requires_static_and_scroll_measurements(self):
        case, evidence = self.overlay_result()
        self.assertEqual(self.result(**case, assertions=evidence)["status"], "passed")
        stages = {**evidence["overflow"]}
        state, = [state for state in evidence["states"] if state["state"] == "show-1-zoom-1"]
        for invalid, stage in (
            ({"states": [*evidence["states"][:-1], {**state, "small": [None, None]}]}, "show-1-zoom-1"),
            ({"overflow": {**stages, "software-scrolledge": None}}, "software-scrolledge"),
            ({"overflow": {**stages, "software-scrolledge": stages["texture-scrolledge"]}}, "software-scrolledge"),
        ):
            with self.subTest(stage=stage, invalid=invalid):
                result = self.result(**case, assertions={**evidence, **invalid})
                self.assertEqual(result["status"], "failed")
                self.assertIn(stage, result["reason"])

    def test_passing_result_with_wrong_metadata_is_rejected(self):
        for changes, reason in (
            ({"test_commit": "stale-commit"}, "different test commit"),
            ({"controller_dpi": 200}, "controller_dpi"),
            ({"zoom": 0}, "zoom"),
            ({"packages": {}}, "package manifests"),
            ({"packages": {"pr": {"source": "stale-source", "sha256": "verified-digest"}}}, "package manifests"),
            ({"packages": {"pr": {"source": SOURCES["pr"], "sha256": "wrong-digest"}}}, "package manifests"),
        ):
            with self.subTest(changes=changes):
                result = self.result(**changes)
                self.assertEqual(result["status"], "failed")
                self.assertIn(reason, result["reason"])

    def test_permission_requires_evidence_that_the_disabled_click_was_rejected(self):
        case = next(asdict(case) for case in first_phase() if case.suite == "permission")
        evidence = self.permission_result()
        self.assertEqual(self.result(**case, assertions=evidence)["status"], "passed")
        for events in (None, 1, False):
            with self.subTest(events=events):
                evidence["disabled"] = {"receiver_input_events": events}
                result = self.result(**case, assertions=evidence)
                self.assertEqual(result["status"], "failed")
                self.assertIn("rejected the click", result["reason"])

    def test_hidpi_permission_requires_wire_density_clicks_and_restored_cursor(self):
        case = next(asdict(case) for case in first_phase() if case.suite == "permission-hidpi")
        evidence = self.permission_result()
        source = {"size": [64, 64], "hotspot": [14, 38], "pixels_sha256": "b" * 64}
        evidence.update(source=source, wire={"outer": {**source, "density": 2.0}})
        click = evidence["enabled"]["input"]
        self.assertEqual(self.result(**case, assertions=evidence)["status"], "passed")
        for stage_name, fields, changed, reason in (
            ("wire", ("outer", "density"), 1, "wire density"),
            ("enabled", ("input",), [], "enabled click"),
            ("restored", ("input",), click[:1], "restored click"),
            ("restored", ("cursor", "hotspot"), [1, 1], "restored cursor"),
            ("restored", ("cursor", "pixels_sha256"), "c" * 64, "restored cursor"),
            ("wire", ("outer", "pixels_sha256"), "d" * 64, "source raster"),
        ):
            with self.subTest(stage=stage_name, fields=fields):
                invalid = deepcopy(evidence)
                entry = invalid[stage_name]
                for field in fields[:-1]:
                    entry = entry[field]
                entry[fields[-1]] = changed
                self.assertIn(reason, self.result(**case, assertions=invalid).get("reason", ""))

    def permission_result(self):
        click = [{"event": "press", "x": 680, "y": 417}, {"event": "release", "x": 680, "y": 417}]
        cursor = {"size": [32, 32], "hotspot": [7, 19], "pixels_sha256": "a" * 64}
        stage = {"cursor": cursor, "input": click}
        forbidden = {**cursor, "hotspot": [0, 0], "pixels_sha256": "f" * 64}
        return {"enabled": stage, "disabled": {"receiver_input_events": 0, "cursor": forbidden},
                "restored": deepcopy(stage)}

    def test_xsettings_requires_the_density_transition_and_two_successful_clicks(self):
        case = next(asdict(case) for case in first_phase() if case.suite == "xsettings")
        click = [{"event": "press", "x": 681, "y": 419}, {"event": "release", "x": 681, "y": 419}]
        pixels = "a" * 64
        stages = {
            "unpublished": {"wire": {"density": 0.0, "cursor_id": 121, "pixels_sha256": pixels}, "input": click},
            "published": {"wire": {"density": 2.0, "cursor_id": 122, "pixels_sha256": pixels}, "input": click},
            "settings": {"read_errors": 0},
        }
        self.assertEqual(self.result(**case, assertions=stages)["status"], "passed")
        for stage, fields, invalid, reason in (
            ("unpublished", ("wire", "density"), 2, "density"),
            ("published", ("wire", "density"), 0, "density"),
            ("published", ("wire", "cursor_id"), 121, "cursor ID"),
            ("published", ("wire", "pixels_sha256"), "b" * 64, "pixels"),
            ("unpublished", ("input",), [], "click"),
            ("published", ("input",), click[:1], "click"),
            ("settings", ("read_errors",), 1, "read errors"),
            ("settings", ("read_errors",), False, "read errors"),
        ):
            with self.subTest(stage=stage, fields=fields):
                evidence = deepcopy(stages)
                entry = evidence[stage]
                for field in fields[:-1]:
                    entry = entry[field]
                entry[fields[-1]] = invalid
                result = self.result(**case, assertions=evidence)
                self.assertEqual(result["status"], "failed")
                self.assertIn(reason, result["reason"])


class ForbiddenRasterTest(unittest.TestCase):
    def test_forbidden_cursor_keeps_the_baseline_raster_when_host_dpi_changes(self):
        baseline = {"size": [32, 32], "hotspot": [0, 0], "pixels_sha256": "a" * 64}
        rows = [{"suite": suite, "status": "passed",
                 "assertions": {"disabled": {"cursor": {**baseline, "pointer": pointer}}}}
                for suite, pointer in (("permission", [200, 350]), ("permission-hidpi", [145, 390]))]
        self.assertEqual(forbidden_raster_errors(rows), [])
        for field, changed in (("size", [16, 16]), ("hotspot", [1, 0]), ("pixels_sha256", "b" * 64)):
            with self.subTest(field=field):
                cursor = rows[1]["assertions"]["disabled"]["cursor"]
                cursor[field] = changed
                self.assertIn("host DPI", forbidden_raster_errors(rows)[0])
                cursor[field] = baseline[field]


class ExtendedCoverageTest(unittest.TestCase):
    def test_cursor_id_replay_declares_the_protocol_fixture_as_its_host(self):
        cases = [case for case in first_phase() if case.suite.startswith("replay")]
        self.assertEqual({case.id for case in cases}, {"x11-replay", "x11-replay-dual"})
        for case in cases:
            with self.subTest(case=case.id):
                self.assertEqual(case.host, PROTOCOL_FIXTURE)
                self.assertIs(case.zoom, True)
                self.assertEqual(package_versions(case.controller, case.host), {case.controller})

    def test_win32_native_evidence_does_not_complete_the_remote_session(self):
        for source, evidence in WIN32_XOR_EVIDENCE.items():
            with self.subTest(source=source):
                coverage = {row["id"]: row for row in extension_matrix(source)}
                native = coverage["extended-win32-xor-cursor-native"]
                self.assertEqual(native["status"], "passed")
                self.assertEqual(native["source"], source)
                self.assertEqual(native["artifact_url"], evidence["artifact_url"])
                self.assertEqual(native["pr_items"], [12])
                if source not in WIN32_XOR_SESSION_EVIDENCE:
                    self.assertEqual(coverage["extended-win32-xor-cursor-session"]["status"], "blocked")

    def test_win32_remote_click_certificate_applies_only_to_the_tested_candidate(self):
        for source, evidence in WIN32_XOR_SESSION_EVIDENCE.items():
            with self.subTest(source=source):
                coverage = {row["id"]: row for row in extension_matrix(source)}
                session = coverage["extended-win32-xor-cursor-session"]
                self.assertEqual(session["status"], "passed")
                self.assertEqual(session["source"], source)
                self.assertEqual(session["artifact_url"], evidence["artifact_url"])
                self.assertEqual(session["controller"], PROTOCOL_FIXTURE)
        coverage = {row["id"]: row for row in extension_matrix("different-source")}
        self.assertEqual(coverage["extended-win32-xor-cursor-session"]["status"], "blocked")

    def test_win32_native_evidence_cannot_pass_for_a_different_candidate(self):
        coverage = {row["id"]: row for row in extension_matrix("different-source")}
        self.assertEqual(coverage["extended-win32-xor-cursor-native"]["status"], "blocked")


class PackageManifestTest(unittest.TestCase):
    def test_bridge_manifest_must_cover_every_bridge_file(self):
        with TemporaryDirectory() as directory:
            packages = Path(directory)
            peer = packages / "peer-pr"
            (peer / "bridge").mkdir(parents=True)
            deb = peer / "rustdesk.deb"
            deb.write_bytes(b"application")
            bridge = {}
            for name in BRIDGE_FILES:
                path = peer / "bridge" / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(name)
                bridge[name] = sha256(path)
            manifest = {"source": SOURCES["pr"], "deb": deb.name, "sha256": sha256(deb), "bridge": bridge}
            manifest_file = peer / "manifest.json"
            manifest_file.write_text(json.dumps(manifest))
            self.assertEqual(peer_input(packages, "pr"), (deb, manifest))
            bridge.pop(BRIDGE_FILES[0])
            manifest_file.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "Bridge manifest"):
                peer_input(packages, "pr")


if __name__ == "__main__":
    unittest.main()

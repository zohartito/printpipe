from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from printpipe.contracts import ArtifactKind, StageStatus
from printpipe.bambu.slicer import (
    BambuCliNotFoundError,
    SliceGateError,
    SliceResult,
    bambu_cli_candidate_paths,
    build_bambu_slice_command,
    classify_slicer_output,
    diagnose_bambu_cli_crash,
    discover_bambu_cli_executable,
    gate_slice,
    parse_slice_estimate_from_text,
    run_bambu_cli_slice_stage,
    run_slice_command,
    slice_result_to_receipt,
)


class FakeRunLayout:
    def __init__(self, slice_dir: Path) -> None:
        self.slice_dir = slice_dir


def test_bambu_cli_candidates_put_env_override_first(tmp_path: Path):
    override = tmp_path / "custom-bambu-studio"
    home = tmp_path / "home"

    candidates = bambu_cli_candidate_paths(
        env={"PRINTPIPE_BAMBU_STUDIO_CLI": str(override), "HOME": str(home)},
        platform="darwin",
    )

    assert candidates[0] == override
    assert Path("/Applications/BambuStudio.app/Contents/MacOS/BambuStudio") in candidates
    assert (
        home / "Applications" / "BambuStudio.app" / "Contents" / "MacOS" / "BambuStudio"
    ) in candidates


def test_bambu_cli_candidates_include_platform_specific_common_paths(tmp_path: Path):
    win_program_files = tmp_path / "Program Files"
    linux_home = tmp_path / "home"

    mac_candidates = bambu_cli_candidate_paths(env={}, platform="darwin")
    win_candidates = bambu_cli_candidate_paths(
        env={"ProgramFiles": str(win_program_files)},
        platform="win32",
    )
    linux_candidates = bambu_cli_candidate_paths(
        env={"HOME": str(linux_home)},
        platform="linux",
    )

    assert Path("/Applications/Bambu Studio.app/Contents/MacOS/BambuStudio") in mac_candidates
    assert (
        win_program_files / "Bambu Studio" / "bambu-studio.exe"
    ) in win_candidates
    assert Path("/usr/bin/bambu-studio") in linux_candidates
    assert linux_home / ".local" / "bin" / "bambu-studio" in linux_candidates


def test_discover_bambu_cli_executable_returns_first_existing_candidate(tmp_path: Path):
    missing = tmp_path / "missing-bambu"
    existing = tmp_path / "existing-bambu"

    discovered = discover_bambu_cli_executable(
        env={"PRINTPIPE_BAMBU_STUDIO_CLI": str(missing), "PATH": ""},
        platform="linux",
        extra_candidates=[existing],
        path_exists=lambda path: path == existing,
    )

    assert discovered == existing


def test_build_bambu_slice_command_uses_explicit_executable_and_output_dir(tmp_path: Path):
    executable = tmp_path / "BambuStudio"
    bundle = tmp_path / "slipper.3mf"
    output_dir = tmp_path / "slice"

    command = build_bambu_slice_command(
        three_mf_path=bundle,
        output_dir=output_dir,
        executable=executable,
    )

    assert command == (
        str(executable),
        "--slice",
        "0",
        "--outputdir",
        str(output_dir),
        str(bundle),
    )


def test_build_bambu_slice_command_reports_missing_executable(tmp_path: Path):
    bundle = tmp_path / "model.3mf"
    output_dir = tmp_path / "slice"

    with pytest.raises(BambuCliNotFoundError) as exc_info:
        build_bambu_slice_command(
            three_mf_path=bundle,
            output_dir=output_dir,
            env={"PATH": ""},
            platform="linux",
            extra_candidates=[tmp_path / "also-missing"],
            path_exists=lambda path: False,
        )

    message = str(exc_info.value)
    assert "Bambu Studio CLI executable was not found" in message
    assert "PRINTPIPE_BAMBU_STUDIO_CLI" in message
    assert str(tmp_path / "also-missing") in message


def test_run_bambu_cli_slice_stage_fails_when_no_executable_is_available(tmp_path: Path):
    bundle = tmp_path / "model.3mf"
    layout = FakeRunLayout(tmp_path / "70_slice")
    candidate = tmp_path / "missing-bambu"
    calls: list[tuple[str | Path, ...]] = []

    receipt = run_bambu_cli_slice_stage(
        three_mf_path=bundle,
        run_layout=layout,
        env={"PATH": ""},
        platform="linux",
        extra_candidates=[candidate],
        path_exists=lambda path: False,
        slice_runner=lambda command, run_layout: calls.append(tuple(command)) or SliceResult(),
    )

    assert receipt.stage == "slice"
    assert receipt.status is StageStatus.FAILED
    assert receipt.message == "Bambu CLI slice failed; executable was not found."
    assert calls == []
    assert str(candidate) in receipt.metrics["checked_candidates"]
    assert receipt.metrics["slice_requested"] is True
    assert receipt.metrics["executable"] is None
    assert receipt.metrics["command"] is None


def test_run_bambu_cli_slice_stage_uses_explicit_executable_without_discovery(tmp_path: Path):
    executable = tmp_path / "fake-bambu"
    bundle = tmp_path / "model.3mf"
    layout = FakeRunLayout(tmp_path / "70_slice")
    calls: list[tuple[tuple[str | Path, ...], object]] = []

    def fake_runner(command, run_layout):
        calls.append((tuple(command), run_layout))
        return SliceResult(return_code=0, time_seconds=123)

    receipt = run_bambu_cli_slice_stage(
        three_mf_path=bundle,
        run_layout=layout,
        executable=executable,
        slice_runner=fake_runner,
    )

    expected_command = (
        str(executable),
        "--slice",
        "0",
        "--outputdir",
        str(layout.slice_dir),
        str(bundle),
    )
    assert calls == [(expected_command, layout)]
    assert receipt.status is StageStatus.SUCCEEDED
    assert receipt.metrics["slice_requested"] is True
    assert receipt.metrics["command"] == expected_command
    assert receipt.metrics["executable"] == str(executable)
    assert receipt.metrics["time_seconds"] == 123


def test_run_bambu_cli_slice_stage_discovers_executable_before_running(tmp_path: Path):
    discovered = tmp_path / "BambuStudio"
    bundle = tmp_path / "model.3mf"
    layout = FakeRunLayout(tmp_path / "70_slice")
    commands: list[tuple[str | Path, ...]] = []

    receipt = run_bambu_cli_slice_stage(
        three_mf_path=bundle,
        run_layout=layout,
        env={"PATH": ""},
        platform="linux",
        extra_candidates=[discovered],
        path_exists=lambda path: path == discovered,
        slice_runner=lambda command, run_layout: commands.append(tuple(command)) or SliceResult(),
    )

    assert commands[0][0] == str(discovered)
    assert receipt.status is StageStatus.SUCCEEDED
    assert receipt.metrics["executable"] == str(discovered)
    assert receipt.metrics["command"] == commands[0]
    assert str(discovered) in receipt.metrics["checked_candidates"]


def test_run_bambu_cli_slice_stage_reports_start_failure(tmp_path: Path):
    executable = tmp_path / "missing-bambu"
    bundle = tmp_path / "model.3mf"
    layout = FakeRunLayout(tmp_path / "70_slice")

    receipt = run_bambu_cli_slice_stage(
        three_mf_path=bundle,
        run_layout=layout,
        executable=executable,
        slice_runner=lambda command, run_layout: (_ for _ in ()).throw(
            FileNotFoundError("missing-bambu")
        ),
    )

    assert receipt.status is StageStatus.FAILED
    assert receipt.message == "Bambu CLI slice failed to start: missing-bambu"
    assert receipt.metrics["executable"] == str(executable)
    assert receipt.metrics["command"][0] == str(executable)


def test_parse_slice_estimate_reads_bambu_gcode_header_patterns():
    text = """
; estimated printing time (normal mode) = 21h 30m 16s
; total filament weight [g] = 195.73
; filament cost = 3.91
; total layer number = 425
"""

    result = parse_slice_estimate_from_text(text)

    assert result.time_seconds == 77416
    assert result.filament_g == 195.73
    assert result.cost == 3.91
    assert result.layer_count == 425


def test_parse_slice_estimate_reads_markdown_summary_patterns():
    text = """
| **Total print time** | **21h 30m 16s** (77,416 s) |
| **Filament \u2014 weight** | **195.73 g** |
| **Filament cost @ $20/kg** | **$3.91** |
| Layer count | 425 |
"""

    result = parse_slice_estimate_from_text(text)

    assert result.time_seconds == 77416
    assert result.filament_g == 195.73
    assert result.cost == 3.91
    assert result.layer_count == 425


def test_parse_slice_estimate_ignores_filament_unit_cost_config():
    text = """
; model printing time: 3m 35s; total estimated time: 3m 55s
; total layer number: 15
; total filament weight [g] : 1.60
; filament_cost = 20
"""

    result = parse_slice_estimate_from_text(text)

    assert result.time_seconds == 215
    assert result.filament_g == 1.6
    assert result.layer_count == 15
    assert result.cost is None


@pytest.mark.parametrize(
    "cost_line",
    [
        "; filament cost = 0.25",
        "; total cost = 0.25",
        "; estimated cost = $0.25",
        "| **Filament cost @ $20/kg** | **$0.25** |",
    ],
)
def test_parse_slice_estimate_reads_explicit_estimated_cost_labels(cost_line: str):
    result = parse_slice_estimate_from_text(cost_line)

    assert result.cost == 0.25


@pytest.mark.parametrize(
    ("output", "expected_error"),
    [
        ("error: mesh has non-manifold edges", "non-manifold"),
        ("warning: object has boundary edges and open contours", "boundary"),
        ("Error: part is outside the print bed boundary", "off-bed"),
        ("support_style organic will be replaced by default", "enum replacement"),
        ("Floating cantilever detected on object 1", "floating cantilever"),
    ],
)
def test_classify_slicer_output_promotes_known_slice_failures(output: str, expected_error: str):
    result = classify_slicer_output(stdout=output, stderr="", return_code=0)

    assert any(expected_error in error.lower() for error in result.errors)


def test_classify_slicer_output_keeps_unknown_warning_nonfatal():
    result = classify_slicer_output(
        stdout="WARNING: ZFiller: both point in subject",
        stderr="",
        return_code=0,
    )

    assert result.return_code == 0
    assert result.errors == ()
    assert result.warnings == ("ZFiller: both point in subject",)


def test_classify_slicer_output_names_unix_signal_crashes():
    result = classify_slicer_output(stdout="", stderr="", return_code=-11)

    assert result.errors == ("slicer terminated by signal 11 (SIGSEGV)",)


def test_diagnose_bambu_cli_crash_recognizes_macos_extruder_mapping_segfault():
    crash_text = """
Exception Type:    EXC_BAD_ACCESS (SIGSEGV)
Thread 0 Crashed:: bambustu_main
0   BambuStudio Slic3r::DynamicPrintConfig::update_values_to_printer_extruders_for_multiple_filaments(...) + 4900
1   BambuStudio Slic3r::Print::update_filament_maps_to_config(...) + 2848
2   BambuStudio Slic3r::ToolOrdering::reorder_extruders_for_minimum_flush_volume(bool) + 1604
"""

    diagnosis = diagnose_bambu_cli_crash(
        return_code=-11,
        stderr="",
        crash_report=crash_text,
        compared_inputs=("direct STL", "PrintPipe generated 3MF"),
    )

    assert diagnosis == {
        "kind": "bambu_cli_segfault",
        "signal": "SIGSEGV",
        "scope": "bambu_cli_runtime",
        "signature": "extruder_filament_mapping",
        "printpipe_bundle_specific": False,
        "evidence": [
            "process terminated by signal 11 (SIGSEGV)",
            "crash stack contains update_values_to_printer_extruders_for_multiple_filaments",
            "crash stack contains update_filament_maps_to_config",
            "crash reproduced across direct STL and PrintPipe generated 3MF",
        ],
        "recommended_next_step": (
            "Use Bambu Studio GUI/manual slicing as the current workaround; "
            "re-test CLI slicing after a Bambu Studio or macOS update."
        ),
    }


def test_run_slice_command_writes_stdout_stderr_logs_and_parsed_result(tmp_path: Path):
    layout = FakeRunLayout(tmp_path / "70_slice")
    command = [
        sys.executable,
        "-c",
        (
            "import sys; "
            "print('; total estimated time = 1h 2m 3s'); "
            "print('; total filament weight [g] = 12.5'); "
            "print('; filament cost = 0.25'); "
            "print('; total layer count = 42'); "
            "print('minor warning', file=sys.stderr)"
        ),
    ]

    result = run_slice_command(command, layout)

    assert result.return_code == 0
    assert result.time_seconds == 3723
    assert result.filament_g == 12.5
    assert result.cost == 0.25
    assert result.layer_count == 42
    assert result.log_path == layout.slice_dir / "bambu_slice_stdout.log"
    assert (layout.slice_dir / "bambu_slice_stdout.log").read_text(encoding="utf-8").startswith(
        "; total estimated time"
    )
    assert (layout.slice_dir / "bambu_slice_stderr.log").read_text(encoding="utf-8") == "minor warning\n"


def test_bambu_plate_warning_fails_slice_even_when_process_succeeds(tmp_path: Path):
    layout = FakeRunLayout(tmp_path / "70_slice")
    warning = "It seems object case has floating regions. Please re-orient the object or enable support generation."
    payload = json.dumps({
        "return_code": 0,
        "error_string": "Success.",
        "sliced_plates": [{"warning_message": ""}, {"warning_message": warning}],
    })
    command = [
        sys.executable, "-c",
        "from pathlib import Path; "
        f"Path({str(layout.slice_dir / 'result.json')!r}).write_text({payload!r})",
    ]

    result = run_slice_command(command, layout)
    receipt = slice_result_to_receipt(result, layout)

    assert result.return_code == 0
    assert receipt.status == StageStatus.FAILED
    assert "floating cantilever" in receipt.message
    assert warning in receipt.message
    saved = json.loads((layout.slice_dir / "slice_result.json").read_text())
    assert warning in saved["errors"][0]


def test_plate_warnings_are_deduplicated_and_not_reused_on_next_slice(tmp_path: Path):
    layout = FakeRunLayout(tmp_path / "70_slice")
    warning = "Check the model's thin features"
    plate_only = "The nozzle may be too small for this filament"
    payload = json.dumps({
        "sliced_plates": [{"warning_message": m} for m in (warning, warning, plate_only)],
    })
    command = [
        sys.executable, "-c",
        "from pathlib import Path; "
        f"Path({str(layout.slice_dir / 'result.json')!r}).write_text({payload!r}); "
        f"print('Warning:', {warning!r})",
    ]

    result = run_slice_command(command, layout)
    assert result.errors == ()
    assert result.warnings == (warning, plate_only)
    following = run_slice_command([sys.executable, "-c", "pass"], layout)
    assert following.warnings == ()


@pytest.mark.parametrize("payload", ["{", "null", '{"sliced_plates": 4}'])
def test_unreadable_plate_report_preserves_slicer_diagnostics(tmp_path: Path, payload: str):
    layout = FakeRunLayout(tmp_path / "70_slice")
    result = run_slice_command([
        sys.executable, "-c",
        "from pathlib import Path; "
        f"Path({str(layout.slice_dir / 'result.json')!r}).write_text({payload!r}); "
        "print('Warning: part is outside the print bed'); raise SystemExit(2)",
    ], layout)

    assert result.return_code == 2
    assert any("off-bed" in error for error in result.errors)
    assert any("result.json" in warning for warning in result.warnings)


def test_run_slice_command_records_gcode_path_when_named_in_output(tmp_path: Path):
    layout = FakeRunLayout(tmp_path / "70_slice")
    gcode_path = layout.slice_dir / "plate_1.gcode"
    command = [
        sys.executable,
        "-c",
        f"from pathlib import Path; p = Path({str(gcode_path)!r}); "
        "p.parent.mkdir(parents=True, exist_ok=True); "
        "p.write_text('; estimated printing time (normal mode) = 2h 3m 4s\\n"
        "; total filament weight [g] = 45.6\\n"
        "; total layer number = 78\\n"
        "; filament cost = 0.91\\n'); print(f'Exported G-code: {p}')",
    ]

    result = run_slice_command(command, layout)

    assert result.gcode_path == gcode_path
    assert result.time_seconds == 7384
    assert result.filament_g == 45.6
    assert result.layer_count == 78
    assert result.cost == 0.91


def test_slice_result_receipt_writes_json_and_exposes_present_artifacts(tmp_path: Path):
    layout = FakeRunLayout(tmp_path / "70_slice")
    layout.slice_dir.mkdir()
    stdout_log = layout.slice_dir / "bambu_slice_stdout.log"
    stderr_log = layout.slice_dir / "bambu_slice_stderr.log"
    gcode_path = layout.slice_dir / "plate_1.gcode"
    stdout_log.write_text("slice estimate\n", encoding="utf-8")
    stderr_log.write_text("warning line\n", encoding="utf-8")
    gcode_path.write_text("gcode\n", encoding="utf-8")
    result = SliceResult(
        return_code=0,
        warnings=("minor internal warning",),
        errors=(),
        time_seconds=3723,
        filament_g=12.5,
        layer_count=42,
        cost=0.25,
        gcode_path=gcode_path,
        log_path=stdout_log,
        stderr_log_path=stderr_log,
    )

    receipt = slice_result_to_receipt(result, layout)

    result_json = layout.slice_dir / "slice_result.json"
    assert json.loads(result_json.read_text(encoding="utf-8")) == {
        "return_code": 0,
        "warnings": ["minor internal warning"],
        "errors": [],
        "time_seconds": 3723,
        "filament_g": 12.5,
        "layer_count": 42,
        "cost": 0.25,
        "gcode_path": str(gcode_path),
        "log_path": str(stdout_log),
        "stderr_log_path": str(stderr_log),
    }
    assert receipt.stage == "slice"
    assert receipt.status is StageStatus.SUCCEEDED
    assert receipt.metrics == {
        "return_code": 0,
        "warnings": ("minor internal warning",),
        "errors": (),
        "time_seconds": 3723,
        "filament_g": 12.5,
        "layer_count": 42,
        "cost": 0.25,
    }
    assert [(artifact.kind, artifact.path, artifact.label) for artifact in receipt.artifacts] == [
        (ArtifactKind.SLICE_LOG, result_json, "Slice result JSON"),
        (ArtifactKind.SLICE_LOG, stdout_log, "Bambu slicer stdout log"),
        (ArtifactKind.SLICE_LOG, stderr_log, "Bambu slicer stderr log"),
        (ArtifactKind.SLICE_LOG, gcode_path, "G-code output"),
    ]


def test_slice_result_receipt_marks_failures_and_skips_absent_artifacts(tmp_path: Path):
    layout = FakeRunLayout(tmp_path / "70_slice")
    layout.slice_dir.mkdir()
    empty_stdout_log = layout.slice_dir / "bambu_slice_stdout.log"
    empty_stdout_log.write_text("", encoding="utf-8")
    result = SliceResult(
        return_code=1,
        warnings=("warning before failure",),
        errors=("slicer exited with return code 1",),
        log_path=empty_stdout_log,
    )

    receipt = slice_result_to_receipt(result, layout)

    assert receipt.status is StageStatus.FAILED
    assert receipt.message == "Bambu CLI slice failed: slicer exited with return code 1."
    assert receipt.metrics["warnings"] == ("warning before failure",)
    assert receipt.metrics["errors"] == ("slicer exited with return code 1",)
    assert [(artifact.path, artifact.label) for artifact in receipt.artifacts] == [
        (layout.slice_dir / "slice_result.json", "Slice result JSON"),
    ]


def test_slice_result_receipt_promotes_signal_crash_message(tmp_path: Path):
    layout = FakeRunLayout(tmp_path / "70_slice")
    result = classify_slicer_output(stdout="", stderr="", return_code=-11)

    receipt = slice_result_to_receipt(result, layout)

    assert receipt.status is StageStatus.FAILED
    assert receipt.message == "Bambu CLI slice failed: slicer terminated by signal 11 (SIGSEGV)."
    assert receipt.metrics["errors"] == ("slicer terminated by signal 11 (SIGSEGV)",)
    assert receipt.metrics["diagnosis"]["scope"] == "bambu_cli_runtime"
    assert receipt.metrics["diagnosis"]["printpipe_bundle_specific"] is None


def test_gate_slice_allows_success_with_noncritical_warnings():
    result = SliceResult(return_code=0, warnings=("ZFiller: both point in subject",), errors=())

    assert gate_slice(result) is result


def test_gate_slice_rejects_hard_failure_with_clear_message():
    result = SliceResult(
        return_code=0,
        warnings=(),
        errors=("floating cantilever detected; retry orientation/support rules",),
    )

    with pytest.raises(SliceGateError, match="floating cantilever"):
        gate_slice(result)

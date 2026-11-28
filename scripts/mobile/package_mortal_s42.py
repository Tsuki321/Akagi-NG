"""Package the published Mortal-S42 ONNX graph for Android in GitHub Actions."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import numpy as np
import onnx
import onnxruntime as ort

from convert_checkpoint import download_checkpoint, make_bundle
from export_models import ATOL, RTOL, SOURCE_REVISION, capture_reference_cases, reference_case, sha256

PUBLISHER = "xzhe121/Mortal-S42-onnx"
REVISION = "2f7ad48bc29dadd9805b1897f3c5b97b76c0d41a"
MODEL_SHA256 = "30381bf21389e2d25d3edf48fed11bf772336ef3daeee67d1bdae7fb9dd30cb4"
OBS_SHAPE = (1, 1012, 34)
ACTION_SHAPE = (1, 46)


def adapt_graph(source: Path, destination: Path) -> None:
    model = onnx.load(source, load_external_data=False)
    graph = model.graph
    if [value.name for value in graph.input] != ["obs", "mask"] or [value.name for value in graph.output] != ["q"]:
        raise ValueError("Unexpected Mortal-S42 inputs or output")

    contracts = (
        (graph.input[0], onnx.TensorProto.FLOAT, OBS_SHAPE),
        (graph.input[1], onnx.TensorProto.BOOL, ACTION_SHAPE),
        (graph.output[0], onnx.TensorProto.FLOAT, ACTION_SHAPE),
    )
    for value, dtype, expected in contracts:
        tensor = value.type.tensor_type
        dims = tensor.shape.dim
        if tensor.elem_type != dtype or len(dims) != len(expected) or tuple(dim.dim_value for dim in dims[1:]) != expected[1:]:
            raise ValueError(f"Unexpected Mortal-S42 tensor layout for {value.name}")
        if dims[0].HasField("dim_value") and dims[0].dim_value != 1:
            raise ValueError(f"Mortal-S42 tensor {value.name} does not accept batch size one")
        dims[0].dim_value = 1

    # Keep the original score computation and expose the name expected by the app.
    graph.node.append(onnx.helper.make_node("Identity", ["q"], ["q_values"]))
    graph.output[0].name = "q_values"
    onnx.checker.check_model(model)
    onnx.save_model(model, destination)


def verify_model(source: Path, graph: Path, native_cli: Path, fixtures: Path):
    _, observations, native_parity, _ = capture_reference_cases(4, fixtures, native_cli)
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    original = ort.InferenceSession(source, sess_options=options, providers=["CPUExecutionProvider"])
    android = ort.InferenceSession(graph, sess_options=options, providers=["CPUExecutionProvider"])
    cases, scores = [], []
    for name, observation in observations:
        mask = observation["mask"][None]
        inputs = {"obs": observation["obs"][None], "mask": mask}
        expected = original.run(["q"], inputs)[0]
        actual = android.run(["q_values"], inputs)[0]
        for values in (expected, actual):
            if values.shape != ACTION_SHAPE or not np.isfinite(values[mask]).all() or not np.isneginf(values[~mask]).all():
                raise ValueError(f"Invalid legal or masked scores for {name}")
        np.testing.assert_allclose(actual[mask], expected[mask], atol=ATOL, rtol=RTOL, err_msg=name)
        if actual.argmax() != expected.argmax():
            raise ValueError(f"Mortal-S42 action changed for {name}")
        cases.append(reference_case(name, 4, mask[0], expected[0]))
        scores.append({"case": name, "argmax": int(expected.argmax()),
                       "max_q_error": float(np.max(np.abs(actual[mask] - expected[mask])))})
    return cases, native_parity, scores


def main() -> None:
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("Package Mortal-S42 in GitHub Actions.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native-cli", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    workspace = args.output / "validation"
    fixtures = workspace / "fixtures"
    fixtures.mkdir(parents=True, exist_ok=True)
    base = f"https://huggingface.co/{PUBLISHER}/resolve/{REVISION}"
    source = workspace / "published.onnx"
    graph = workspace / "model.onnx"
    report = {"passed": False, "source": f"{base}/model.onnx", "source_sha256": MODEL_SHA256}
    try:
        download_checkpoint(report["source"], source)
        if sha256(source) != MODEL_SHA256:
            raise ValueError("Mortal-S42 ONNX source SHA-256 does not match")
        adapt_graph(source, graph)
        cases, native_parity, scores = verify_model(source, graph, args.native_cli.resolve(), fixtures)
        report["4p"] = {
            "model": {
                "file": graph.name, "sha256": sha256(graph), "source": report["source"],
                "source_sha256": MODEL_SHA256, "players": 4, "version": 4,
                "observation_shape": OBS_SHAPE, "mask_shape": ACTION_SHAPE,
                "score_semantics": "legal_masked_dueling_q", "inference": "deterministic_fp32_cpu",
                "native_compatible": True, "native_source": SOURCE_REVISION, "license": "LICENSE.txt",
            },
            "native_parity": native_parity, "numerical_parity": scores,
        }
        notices = []
        for filename in ("NOTICE", "LICENSE", "LICENSE.AGPL"):
            path = workspace / filename
            download_checkpoint(f"{base}/{filename}", path)
            notices.append(path.read_text(encoding="utf-8"))
        bundle = args.output / "Mortal-S42.akagimodel"
        make_bundle(4, "Mortal-S42", workspace, cases, report, bundle, license_text="\n\n".join(notices))
        (args.output / "SHA256SUMS.txt").write_text(f"{sha256(bundle)}  {bundle.name}\n", encoding="utf-8")
        report["passed"] = True
        print(f"PASS: published Mortal-S42 ONNX and Android graph agree on {len(cases)} real reference observations.")
    finally:
        (args.output / "conversion-report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

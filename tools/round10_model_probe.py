"""One real diagnostic of the small model; never bypasses checks in the app."""

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.local_model import LocalModel, ModelError
from app.qa import validate_answer


def main():
    report = json.loads((ROOT / "docs/evaluations/round10/workflow.json").read_text(encoding="utf-8"))
    case = next(q for q in report["questions"] if q["question"] == "线程的默认栈大小是多少？")
    result = {
        "question": case["question"], "model": "qwen2:1.5b", "real_local_inference": True,
        "scope": "Diagnostic only: app already rejects this evidence gap before inference.",
        "sources": case["sources"], "app_outcome": case["diagnostics"]["outcome"],
        "expected_support": False,
        "reason": "The excerpt mentions each thread has a stack, but contains no default size.",
    }
    started = time.monotonic()
    try:
        answer = LocalModel().generate(case["question"], case["sources"])
        result["raw_result"] = answer
        try:
            result["validated_claims"] = validate_answer(answer, case["sources"], case["question"])
        except ModelError as error:
            result["validation_error"] = {"kind": error.kind, "message": str(error)}
        result["model_abstained"] = answer["insufficient"]
        result["manual_support_review"] = (
            "Model correctly selected no passage." if answer["insufficient"]
            else "Model selected related text that does not supply the default size. Not a supported answer."
        )
    except ModelError as error:
        result["model_error"] = {"kind": error.kind, "message": str(error)}
    result["elapsed_seconds"] = round(time.monotonic() - started, 2)
    output = ROOT / "docs/evaluations/round10/model-insufficient-probe.json"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

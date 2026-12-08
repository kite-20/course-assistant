"""Read-only retrieval and real inference against the approved, already installed model."""

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.local_model import LocalModel
from app.qa import validate_answer
from app.retrieval import retrieve
from app.storage import Storage


if __name__ == "__main__":
    storage = Storage()
    courses = storage.query("SELECT id,name FROM courses WHERE owner_id='local' ORDER BY created_at")
    course = next(course for course in courses if course["name"] == "操作系统 · 示例")
    question = sys.argv[1] if len(sys.argv) > 1 else "进程和线程有什么区别？"
    evidence = retrieve(storage, course["id"], question)
    print(json.dumps({"question": question, **evidence}, ensure_ascii=False), flush=True)
    if evidence["sources"]:
        started = time.monotonic()
        answer = LocalModel().generate(question, evidence["sources"])
        print(json.dumps({"seconds": round(time.monotonic() - started, 2), "raw": answer},
                         ensure_ascii=False), flush=True)
        print(json.dumps({"claims": validate_answer(answer, evidence["sources"])},
                         ensure_ascii=False), flush=True)

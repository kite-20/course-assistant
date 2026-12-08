"""Finite explicit behavior checks, not a general entailment or reasoning engine."""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Requirement:
    action: str
    condition: str = ""

    @property
    def label(self):
        condition = {"held": "锁被其他线程持有时", "free": "锁可用时",
                     "success": "成功时", "failure": "失败时"}.get(self.condition, "")
        action = {"returns": "是否返回", "entry": "能否进入临界区",
                  "update": "是否更新值"}[self.action]
        return condition + action


FUNCTION = re.compile(r"(?<![a-z0-9_])([a-z_]\w*)\s*\(", re.I)
HELD = re.compile(
    r"锁(?:已经|已)?(?:被|由)(?:另一个|另外一个|另一|其他|别的)线程持有|"
    r"锁(?:已经|已)?(?:被)?占用|(?:已经|已)有持有者|当持有锁的线程在临界区时"
)
FREE = re.compile(r"(?:没有|无|未有)(?:其他|任何)?线程持有锁|锁(?:未被占用|可用|是可用的)")
PREDICATES = {
    "returns": re.compile(r"(?:该调用|调用|操作|它|会|能|不|无法|不能|不会|就|将|直接|正常|立即|最终|[a-z0-9_()])+返回"),
    "entry": re.compile(r"(?:无法|不能|不允许|不会|可以|能够|能|会|将|就|，|,)进入临界区"),
    "update": re.compile(r"更新(?:为|值|数据)|(?:值|数据)(?:被)?更新"),
}
UNCERTAIN = re.compile(r"可能|也许|不一定|无法确定|不能保证|取决于|是否|能否|会不会|能不能|[？?]")


def question_requirements(question):
    q = re.sub(r"\s+", "", question).lower()
    requirements = []
    condition = "free" if FREE.search(q) else "held" if HELD.search(q) else ""
    if re.search(r"(?:会|能|是否|能否|可否|会不会|能不能)返回(?:吗|么|[，,？?]|$)", q):
        requirements.append(Requirement("returns", condition))
    if re.search(r"(?:能|能否|是否|可否|会|可以)(?:够)?进入临界区(?:吗|么|[，,？?]|$)", q):
        requirements.append(Requirement("entry", condition))
    if re.search(r"(?:是否|会不会|能否|能不能)更新(?:值|数据)?|更新(?:值|数据)吗", q):
        conditions = [name for word, name in (("成功", "success"), ("失败", "failure")) if word in q]
        requirements.extend(Requirement("update", name) for name in (conditions or [""]))
    return tuple(dict.fromkeys(requirements))


def requirement_hits(question, text):
    requirements = question_requirements(question)
    if not requirements:
        return set()
    compact = re.sub(r"\s+", "", text).lower()
    functions = set(FUNCTION.findall(question.lower()))
    # Function boundaries prevent lock() and unlock() from substituting for one another.
    if functions and not functions.intersection(FUNCTION.findall(compact)):
        return set()
    noun_operation = "条件存储" if re.search(r"条件(?:式)?存储", question) else None
    if noun_operation and not re.search(r"条件(?:式)?存储", compact):
        return set()
    hits = set()
    for sentence in re.findall(r"[^。！？!?；;]+[。！？!?；;]?", compact):
        # Do not bind success to a predicate in the following failure branch.
        branches = re.split(r"(?=(?:成功|失败)时[，,])", sentence)
        for branch in branches:
            if UNCERTAIN.search(branch):
                continue
            named = set(FUNCTION.findall(branch))
            if functions and named and not named.issubset(functions):
                continue
            for requirement in requirements:
                if not PREDICATES[requirement.action].search(branch):
                    continue
                condition = requirement.condition
                if condition in {"success", "failure"}:
                    word = "成功" if condition == "success" else "失败"
                    if not re.search(word + r"时[，,]", branch):
                        continue
                elif condition == "held":
                    if FREE.search(branch) or not HELD.search(branch):
                        continue
                    if requirement.action == "entry" and not re.search(
                        r"(?:其他|另一个|另一|另外一个)线程[^。；]{0,20}进入临界区", branch,
                    ):
                        continue
                elif condition == "free":
                    if not FREE.search(branch):
                        continue
                elif re.search(r"如果|只有|当.+时|成功时|失败时", branch):
                    # A conditional statement does not establish unconditional behavior.
                    continue
                hits.add(requirement)
    return hits


def missing_requirements(question, texts):
    hits = set().union(*(requirement_hits(question, text) for text in texts))
    return [requirement.label for requirement in question_requirements(question) if requirement not in hits]


def only_behavior_requirements(question):
    """Leave evidence for additional open questions available to the selector."""
    return bool(question_requirements(question)) and not re.search(
        r"什么|几|多少|怎样|如何|为什么|为何|原因|哪些|定义|区别|步骤|过程|证明", question,
    )

"""Case workflow shared by the HTTP routes."""

from uuid import uuid4

from .features import describe
from .geometry import parse_sketch
from .matcher import OfflineMatcher, Reference
from .revisions import RevisionError, build_vein_revision, revision_title
from .samples import TAXA, trials


class DeskError(ValueError):
    def __init__(self, message, status=400):
        self.status = status
        super().__init__(message)


def title_of(value, fallback):
    if value is None or value == "":
        return fallback
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 80:
        raise DeskError("标题应为 1 至 80 个字符。")
    return value.strip()


class Desk:
    def __init__(self, store, adapter=None):
        self.store = store
        self.adapter = adapter if adapter is not None else OfflineMatcher()

    def bootstrap(self):
        refs = self.store.snapshot()
        return {"taxa": TAXA, "trials": trials(), "reference_count": len(refs), "cases": self.store.cases()}

    def load(self, case_id):
        case = self.store.get_case(case_id)
        if case is None:
            raise DeskError("找不到这张观察稿。", 404)
        return case

    def analyze(self, case, *, new=False):
        profile = describe(parse_sketch(case["sketch"]))
        refs = self.store.snapshot()
        answer = self.adapter.rank(profile, refs)
        verdict_id = uuid4().hex
        self.store.save_verdict(case, verdict_id, answer, [ref.id for ref in refs], new=new)
        return {**self.load(case["id"]), "active_verdict": verdict_id}

    def submit(self, sketch, title):
        valid = parse_sketch(sketch)
        case = {"id": uuid4().hex, "title": title_of(title, "未命名观察"), "sketch": valid.wire()}
        return self.analyze(case, new=True)

    def rerun(self, case_id):
        return self.analyze(self.load(case_id))

    def revise_vein(self, case_id=None, body=None, points=None, title=None, **kwargs):
        """Create an immutable one-stroke revision of an archived case.

        The source case and all of its verdicts are never updated.  The
        revised sketch becomes a brand-new case (with its own new verdict)
        linked back to the source through ``source_id`` and a ``change``
        descriptor that records the edited vein position.

        Accepted call styles::

            revise_vein(case_id, {"vein_index": 2, "points": [...]})
            revise_vein(case_id, 2, [[x, y], ...])
            revise_vein({"case_id": id, "vein_index": 2, "points": [...]})
        """
        if isinstance(body, int):
            body = {"vein_index": body, "points": points}
            if title is not None:
                body["title"] = title
        elif body is None:
            body = dict(kwargs)
            if points is not None:
                body.setdefault("points", points)
            if title is not None:
                body["title"] = title
        if not isinstance(body, dict):
            raise DeskError("请求须为 JSON 对象。")
        if case_id is None:
            case_id = (body.get("case_id") or body.get("source_id")
                       or body.get("source_case_id") or body.get("origin_id"))
        if not case_id:
            raise DeskError("请指定要修订的原案卷。")
        source = self.load(case_id)
        try:
            wire, change = build_vein_revision(source, body)
            new_title = revision_title(source["title"], body.get("title"))
        except RevisionError as exc:
            raise DeskError(str(exc), exc.status) from exc
        revision = {
            "id": uuid4().hex,
            "title": new_title,
            "sketch": wire,
            "source_id": case_id,
            "change": change,
        }
        # analyze() persists the new case row and a fresh verdict using the
        # current library; the source row stays untouched.
        result = self.analyze(revision, new=True)
        # Give the caller the refreshed original case with its revision list.
        result["source_case"] = self.load(case_id)
        result["revision"] = change
        result["vein_revision"] = change
        return result

    # Convenience aliases for callers using different workflow vocabulary.
    edit_vein = revise_vein
    correct_vein = revise_vein
    amend_vein = revise_vein
    create_revision = revise_vein
    revise = revise_vein

    def enroll(self, case_id, taxon, title):
        if not isinstance(taxon, str) or taxon not in TAXA:
            raise DeskError("请选择展馆内的标本类。")
        case = self.load(case_id)
        ref = Reference(uuid4().hex, taxon, title_of(title, case["title"]), case["sketch"])
        record, added = self.store.add_reference(ref, case_id)
        if not added and record["taxon"] != taxon:
            raise DeskError("这张观察稿已补录到其他类。", 409)
        return {"reference": record, "added": added, "case": self.load(case_id)}

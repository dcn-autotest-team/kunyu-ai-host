"""Shared, extractive evidence gate; a BM25 candidate is not yet an answer."""
import re
import unicodedata

from host import vocab
from host.kb.base import default_evidence_chars, default_top_k
from host.kb.local_pack import content_query, normalize_query, tokens
from utils.presenter_identity import PRESENTER_ALIASES


_OWNER = re.compile(r"(?:负责人?|责任人|牵头人?|对接人?|经办人?|联系人|承办)(?:姓名)?")
_WHEN = re.compile(r"什么时候|什么时间|何时|哪一天|哪天|周几|几号|几点钟?|日期|时间")
_TIME_VALUE = re.compile(
    r"(?:星期|礼拜|周)[一二三四五六日天]|[今明后昨][天日]|上周|下周|上午|下午|中午|晚上|"
    r"[零〇一二三四五六七八九十两\d]+[年月日号点时分]|[0-9]{1,2}[:：]\d\d|\d+[-./]\d+[-./]\d+")
_WHERE = re.compile(
    r"地点|地址|会址|"
    r"(?:在|是|到|于)?(?:什么|哪个|哪一个|哪一|哪)(?:环境|场地|会议室|会场|城市|地方|位置)|"
    r"(?:环境|场地|会议室|会场|城市)(?:是|在)?(?:什么|哪里|哪儿|哪|哪个)|"
    r"(?:在|于)哪(?!里|儿|个|些|一|天|项|边|时)|"
    r"(?:在|是)?(?:哪里|哪儿|何处|什么地方)")
_PLACE_VALUE = re.compile(r"地点|地址|会址|会场|场地|设在|位于|中心|酒店|大厦|[路街楼栋馆厅室区]")
_QUESTION = re.compile(
    r"(?:是|由|有)?(?:谁|哪位(?:同事)?)(?:来|是)?|具体|^[请是]|的|"
    r"哪些|哪一些|哪一项|哪几[个项种]|哪个|哪一个|哪项|"
    r"(?:定在|改在|是在|要|在|是|了|为)(?=\s|$)")
# Spoken questions often open with the wake word and a discourse 那:
# 「小泰，那联调验收由谁负责？」. Keep 那天/那里/那时 intact (real content).
_LEADING_CUE = re.compile(
    r"^(?:(?:" + "|".join(map(re.escape, (*PRESENTER_ALIASES, "主持人"))) + r")|"
    r"那么|那(?!天|里|边|时|儿|些|样)|这个|那个|然后|接下来|另外|还有|"
    r"嗯+|哦+|啊+|呃+)[\s,，:：、]*")
split_sentences = re.compile(r"(?<=[。！？!?；;])|\n").split


class EvidenceQuery:
    """Require both the requested subject and an answer to the requested field.

    ``aliases`` is the meeting glossary's synonym map (#324/#416): the spoken
    variant must be expanded *before* the subject/field split, otherwise the
    gate checks spelling the documents never use while BM25 already matched
    the canonical term and the hit is thrown away.
    """

    def __init__(self, question, aliases=None):
        raw = normalize_query(question)
        if aliases:
            raw = vocab.apply_aliases(raw, aliases)
        # Same alias implementation as the BM25 query (`content_query`), so
        # retrieval and the gate can never disagree on the canonical spelling.
        subject = content_query(question.replace("什么地方", "哪里"), aliases=aliases)
        while True:
            cleaned = _LEADING_CUE.sub("", subject, count=1).strip()
            if cleaned == subject:
                break
            subject = cleaned
        self.field = None
        if _WHEN.search(raw):
            self.field = _TIME_VALUE
            subject = re.sub(r"(?:截止|开始|进行)$", "", _WHEN.sub(" ", subject).strip())
        elif _WHERE.search(raw):
            self.field = _PLACE_VALUE
            subject = _WHERE.sub(" ", subject)
            # content_query already dropped 什么/哪个, leaving the field noun
            # (「联调验收在 环境」); it is not part of the subject.
            cleaned = re.sub(
                r"(?:在)?\s*(?:什么|哪个|哪一个|哪一|哪)?\s*"
                r"(?:环境|场地|会议室|会场|城市|地方|位置)\s*$", " ", subject.strip()).strip()
            if cleaned:
                subject = cleaned
        elif _OWNER.search(raw):
            self.field = _OWNER
            subject = re.sub(r"工作$", "", _OWNER.sub(" ", subject).strip())
        if self.field in (_TIME_VALUE, _PLACE_VALUE):
            subject = re.sub(r"(?:举行|举办|召开)$", "", subject.strip())
        self.subject = _QUESTION.sub(" ", subject.strip()).strip()
        words = tokens(self.subject)
        self.terms = set(words)
        self.focus = words[-1] if words else None
        self.identifiers = {w for w in words if w.isascii()}

    def score(self, sentence, *, allow_short=False):
        sentence = unicodedata.normalize("NFKC", sentence.strip())
        if not sentence or sentence.endswith(("?", "...")):
            return 0
        if self.field and not self.field.search(sentence):
            return 0
        if not self.terms:
            return int(self.field is not None)
        matched = self.terms.intersection(tokens(sentence))
        # A shared prefix mustn't stand in for a missing detail or identifier.
        if self.focus not in matched or not self.identifiers.issubset(matched):
            return 0
        # Demand a majority, not an even split such as 员工名单提交 vs
        # 参会名单提交. An explicit matching identifier can break a tie.
        if 2 * len(matched) + bool(self.identifiers) <= len(self.terms):
            # A shortened subject must start a clause or follow the role verb:
            # 负责验收记录 can elaborate 联调验收, not 负责安全验收.
            if not allow_short or self.field is not _OWNER:
                return 0
            clauses = re.split(r"[,;:]|\s+", _OWNER.sub(" ", sentence))
            if not any(c.startswith(self.focus) for c in clauses):
                return 0
        return len(matched)


def retrieve_evidence(provider, meeting_id, question, *, top_k=0, max_chars=0,
                      aliases=None):
    """Use the same bounded candidate set for the director and host Q&A.

    ``aliases`` may carry the meeting glossary map the caller already read
    (#419); ``None`` reads it here so one request cannot fetch it twice.
    """
    hits = provider.retrieve(meeting_id, question, top_k=top_k or default_top_k(),
                             max_chars=max_chars or default_evidence_chars())
    # Semantic adapters have their own score calibration; lexical overlap
    # would reject legitimate paraphrases. Never compare BM25 with that score.
    if getattr(provider, "name", None) != "local" or not hits:
        return hits
    if aliases is None:
        aliases = vocab.aliases(meeting_id)
    query = EvidenceQuery(question, aliases)
    # e.g. a schedule names 联调验收 and a separate line names the person
    # responsible for 验收记录. Don't infer that person for *every* 验收.
    anchored = {h.doc_id for h in hits if h.doc_id and query.field is _OWNER
                and (query.subject in h.section or query.subject in h.text)}
    scored = []
    for hit in hits:
        # Memory hits are already gated by BM25 confidence plus the recap
        # route (#332). Applying the field/subject gate here would reject
        # "上次定了什么" → "上周确定采用方案B" (no shared bigrams).
        if getattr(hit, "source", "") == "memory":
            scored.append((1.0, hit))
            continue
        best = max(query.score(s, allow_short=hit.doc_id in anchored)
                   for s in split_sentences(hit.text))
        if best:
            scored.append((best, hit))
    # Stable sort: provider order (BM25/route) breaks ties.
    return [hit for _, hit in sorted(scored, key=lambda pair: pair[0], reverse=True)]

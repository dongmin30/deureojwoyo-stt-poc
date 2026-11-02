"""LLM 보정 결과를 '발음이 비슷한 수정'만 남기도록 거르는 안전장치.

LLM 은 STT 원문을 고치다가 원문에 없는 말을 지어내거나(STT '맨누리' → LLM '할아버지') 낱말을 빼먹는다.
STT 오류는 '소리가 비슷한 다른 글자'로 적힌 것이므로, 원문과 보정문을 낱말 단위로 맞대어
- 소리(자모)가 충분히 비슷한 교체, 띄어쓰기만 다른 교체, 방언 사전에 있는 교체 → 채택
- 그 밖의 교체, 낱말 삭제, 낱말 추가 → 거부하고 원문 유지
한다.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

# 한글 음절 → 초성·중성·종성 (종성 없음은 생략)
_CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
_JUNG = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"
_JONG = " ㄱㄲㄳㄴㄵㄶㄷㄹㄺㄻㄼㄽㄾㄿㅀㅁㅂㅄㅅㅆㅇㅈㅊㅋㅌㅍㅎ"

# 이 값 이상이면 '소리가 비슷하다'고 본다 (자모 단위 유사도). 실측:
#   채택: 무난↔문안 0.91, 문나↔뭇나 0.80, 복번↔못본 0.50
#   거부: 진하그로↔일찍 0.27, 맨누리↔할아버지 0.25, 정구지↔부추 0.18(사전에 있으면 채택)
SIMILARITY_THRESHOLD = 0.5
# STT 오인식은 대개 음절 수를 유지한다 (간주→간호사 처럼 음절이 늘어난 교체는 지어낸 것으로 본다).
# 긴 구간은 조사·어미 차이를 감안해 1음절까지 허용.


def to_jamo(text: str) -> str:
    out = []
    for ch in text:
        code = ord(ch) - 0xAC00
        if 0 <= code < 11172:
            out.append(_CHO[code // 588])
            out.append(_JUNG[(code % 588) // 28])
            jong = _JONG[code % 28]
            if jong != " ":
                out.append(jong)
        elif not ch.isspace():
            out.append(ch)
    return "".join(out)


def sound_similarity(a: str, b: str) -> float:
    ja, jb = to_jamo(a), to_jamo(b)
    if not ja and not jb:
        return 1.0
    return SequenceMatcher(None, ja, jb, autojunk=False).ratio()


# 발음이 어눌한 화자는 예사소리·된소리·거센소리(ㄱ/ㄲ/ㅋ …)와 요즘 소리가 같은 모음(ㅐ/ㅔ …)을 구별하기 어렵고,
# STT 도 이를 서로 바꿔 적는다. '발음 보정' 모드에서는 이 소리들을 같은 소리로 보고 잰다.
_CONFUSABLE = str.maketrans("ㄲㅋㄸㅌㅃㅍㅉㅊㅆㅐㅒㅙㅚ", "ㄱㄱㄷㄷㅂㅂㅈㅈㅅㅔㅖㅞㅞ")


def lenient_similarity(a: str, b: str) -> float:
    """sound_similarity 와 같지만 헷갈리기 쉬운 자음·모음을 같은 소리로 본다. 실측: 주민샌터↔주민센터 0.90 → 1.0, 노인일짜리↔노인일자리 0.92 → 1.0"""
    ja, jb = to_jamo(a).translate(_CONFUSABLE), to_jamo(b).translate(_CONFUSABLE)
    if not ja and not jb:
        return 1.0
    return SequenceMatcher(None, ja, jb, autojunk=False).ratio()


def _strip(text: str) -> str:
    return "".join(ch for ch in text if ch.isalnum())


# 방언 → 표준어 변환은 음절 수가 더 많이 바뀌므로(할라카는데→하려고 하는데) 음절 차는 2까지 허용.
# 실측: 채택 복시롭게→복스럽게 0.80, 할라카는데→하려고하는데 0.72, 동구시리한→동그스름한 0.72, 맨누리는→맏며느리는 0.64
#       거부 진학으로→친절하게 0.50 (LLM 이 지어낸 말)
STANDARD_THRESHOLD = 0.6
STANDARD_MAX_SYLLABLE_DIFF = 2
# STT 가 사전 방언 낱말을 비슷한 소리로 적은 경우(뭇나→문나 0.80)도 사전 낱말로 인정하는 기준
DICT_FUZZY_THRESHOLD = 0.75


def guard_standardization(dialect: str, standard: str, dictionary: dict[str, str] | None = None) -> tuple[str, list[dict]]:
    """방언 문장 → 표준어 문장 변환 중 근거 있는 것(소리가 비슷하거나 사전에 있는 낱말)만 반영."""
    return guard_correction(dialect, standard, dictionary, threshold=STANDARD_THRESHOLD,
                            max_syllable_diff=STANDARD_MAX_SYLLABLE_DIFF, trust_dictionary_source=True)


def guard_correction(raw: str, corrected: str, dictionary: dict[str, str] | None = None, *,
                     threshold: float = SIMILARITY_THRESHOLD, max_syllable_diff: int | None = None,
                     trust_dictionary_source: bool = False, lenient: bool = False) -> tuple[str, list[dict]]:
    """raw 를 기준으로 corrected 의 수정 중 믿을 만한 것만 반영한 문장과, 거부한 수정 목록을 돌려준다.

    max_syllable_diff 가 None 이면 3음절 이하 0, 4음절 이상 1 음절 차이까지 허용.
    trust_dictionary_source 이면 원문 구간에 사전의 방언 낱말이 있을 때 LLM 의 표준어 표현을 그대로 채택.
    lenient 이면 소리 비교에 lenient_similarity 를 쓴다 (발음이 어눌한 화자).
    """
    sim = lenient_similarity if lenient else sound_similarity
    raw_words, cor_words = raw.split(), corrected.split()
    dict_pairs = {(_strip(k), _strip(v)) for k, v in (dictionary or {}).items()}
    out: list[str] = []
    rejected: list[dict] = []
    matcher = SequenceMatcher(None, raw_words, cor_words, autojunk=False)
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        src, dst = " ".join(raw_words[i1:i2]), " ".join(cor_words[j1:j2])
        if op == "equal":
            out.append(src)
        elif op == "replace" and (i2 - i1) == (j2 - j1) > 1:
            # 낱말 수가 같으면 낱말끼리 하나씩 판단 (같은 낱말이 섞여 유사도가 부풀려지는 것을 막음)
            for sw, dw in zip(raw_words[i1:i2], cor_words[j1:j2]):
                if _accept(sw, dw, dict_pairs, threshold, max_syllable_diff, trust_dictionary_source, sim):
                    out.append(dw)
                else:
                    out.append(sw)
                    rejected.append({"from": sw, "to": dw, "reason": "발음 다름"})
        elif op == "replace" and _accept(src, dst, dict_pairs, threshold, max_syllable_diff, trust_dictionary_source, sim):
            out.append(dst)
        elif op == "insert":
            # 원문에 없던 낱말 추가: 앞 낱말과 붙여 쓴 것을 띄운 경우 등은 replace 로 잡히므로 여기선 거부
            rejected.append({"from": "", "to": dst, "reason": "추가"})
        else:
            if src:
                out.append(src)
            rejected.append({"from": src, "to": dst, "reason": "삭제" if op == "delete" else "발음 다름"})
    return " ".join(w for w in out if w), rejected


def _accept(src: str, dst: str, dict_pairs: set[tuple[str, str]], threshold: float,
            max_syllable_diff: int | None, trust_dictionary_source: bool, sim=sound_similarity) -> bool:
    s, d = _strip(src), _strip(dst)
    if s == d:  # 띄어쓰기·문장부호만 다름
        return True
    if any(_has_dict_word(k, src) and v in d and _same_rest(s.replace(k, "", 1), d.replace(v, "", 1), threshold, sim)
           for k, v in dict_pairs if k and v):
        return True  # 사전에 근거한 교체 (사전 낱말 말고 나머지는 그대로일 때만: 우째해야 ↛ 왜그러니어떻게해야)
    if not trust_dictionary_source and any(k in s and k not in d for k, _ in dict_pairs if _syllables(k) >= 2):
        return False  # 사전에 있는 방언 낱말을 다른 말로 바꾸지 않는다 (배차 → 배치)
    if _negated(src) and not _negated(dst) or trust_dictionary_source and _negated(dst) and not _negated(src):
        # 있다↔없다, 안·못 삭제는 소리가 비슷해도 뜻이 뒤집힌다 (실측: 효과가 없습니다 → 있습니다).
        # STT 가 못 들은 부정을 되살리는 것(복번 → 못 본)은 보정 단계에서만 허용
        return False
    if trust_dictionary_source and not _keeps_dict_meanings(src, d, dict_pairs):
        return False  # 사전 방언 낱말을 표준어로 옮기다 빠뜨리면 뜻이 바뀐다 (무사=왜 누락)
    if trust_dictionary_source and abs(_syllables(s) - _syllables(d)) <= TRUSTED_MAX_SYLLABLE_DIFF and any(
            k and (_has_dict_word(k, src) or sound_similarity(k, s) >= DICT_FUZZY_THRESHOLD) for k, _ in dict_pairs):
        # 원문에 사전의 방언 낱말(또는 STT 가 비슷한 소리로 적은 형태, 예: 뭇나→'문나')이 있으면 LLM 의 표준어 표현을 채택
        return True
    allowed = max_syllable_diff if max_syllable_diff is not None else (1 if _syllables(s) >= 4 else 0)
    if abs(_syllables(s) - _syllables(d)) > allowed:
        return False
    if sim(s, d) < threshold:
        return False
    if not trust_dictionary_source and (len(src.split()) > 1 or len(dst.split()) > 1):
        # 여러 낱말 구간은 같은 글자가 섞여 유사도가 부풀려지므로 실제로 바뀐 부분만 다시 본다
        # (실측: 시간을 맞춰와 → 시간 맞춰 먹었니 는 전체 0.67 이지만 바뀐 곳은 와 → 먹었니)
        return _changed_parts_ok(s, d, threshold, sim)
    return True


def _changed_parts_ok(s: str, d: str, threshold: float, sim=sound_similarity) -> bool:
    """글자 단위로 맞대어 바뀐 조각마다 소리가 비슷하고 음절 수가 1 넘게 변하지 않았는지. 빠지거나 더해진 조각은 1음절(조사·띄어쓰기 차이)까지."""
    for op, i1, i2, j1, j2 in SequenceMatcher(None, s, d, autojunk=False).get_opcodes():
        a, b = s[i1:i2], d[j1:j2]
        if op == "equal":
            continue
        if op in ("insert", "delete"):
            if _syllables(a) + _syllables(b) > 1:
                return False
        elif abs(_syllables(a) - _syllables(b)) > 1 or sim(a, b) < threshold:
            return False
    return True


def _keeps_dict_meanings(src: str, d: str, dict_pairs: set[tuple[str, str]]) -> bool:
    """원문 구간의 사전 방언 낱말마다 그 낱말이나 뜻(앞 두 글자, 활용 허용)이 표준어 쪽에 남아 있는지.
    실측: 요번 추석때도 무사 → 이번 추석에도 ('무사'=왜 를 빠뜨림) 거부"""
    return all(k in d or v[:2] in d for k, v in dict_pairs if k and v and _has_dict_word(k, src))


def _has_dict_word(key: str, text: str) -> bool:
    """사전 방언 낱말이 text 에 있는지. 한 음절 낱말(와→왜)은 다른 낱말 속 글자(맞춰와, 사과와)와 헷갈리므로 낱말 전체가 같을 때만."""
    if _syllables(key) >= 2:
        return key in _strip(text)
    return any(_strip(w) == key for w in text.split())


def _syllables(text: str) -> int:
    return sum(1 for ch in text if 0xAC00 <= ord(ch) <= 0xD7A3)


# 사전 방언 낱말이 든 구간이라도 LLM 이 이만큼 넘게 음절을 늘리거나 줄이면 말을 덧붙인 것으로 본다
# (실측: 우째해야 → 왜그러니어떻게해야 +5 거부, 할라카는데 → 하려고하는데 +1, 뭇나 → 먹었어요 +2 채택)
TRUSTED_MAX_SYLLABLE_DIFF = 3


def _same_rest(rest_src: str, rest_dst: str, threshold: float, sim=sound_similarity) -> bool:
    """사전 낱말을 뺀 나머지가 같거나, 소리가 비슷하고 음절 수가 거의 같은지."""
    if rest_src == rest_dst:
        return True
    return abs(_syllables(rest_src) - _syllables(rest_dst)) <= 1 and sim(rest_src, rest_dst) >= threshold


_NEGATION_RE = re.compile(r"없|않|못|아니|(?:^|\s)안(?:\s|$)")


def _negated(text: str) -> bool:
    return bool(_NEGATION_RE.search(text))


# STT 가 사전 방언 낱말을 소리만 조금 다르게 적은 경우(메누리 → '맨누리', 어데 → '어대')를 사전 낱말로 되돌리는 기준.
# ㅐ/ㅔ 처럼 요즘 발음이 같은 모음은 같은 소리로 보고 잰다. 실측: 맨누리↔메누리 0.92, 어대↔어데 1.0
# 거부: 어제↔어데 0.75 (자음이 다르면 다른 낱말)
SNAP_THRESHOLD = 0.85
_MERGED_VOWELS = str.maketrans("ㅐㅒㅙㅚ", "ㅔㅖㅞㅞ")


def _merged_similarity(a: str, b: str) -> float:
    ja, jb = to_jamo(a).translate(_MERGED_VOWELS), to_jamo(b).translate(_MERGED_VOWELS)
    return SequenceMatcher(None, ja, jb, autojunk=False).ratio()


def snap_to_dictionary(text: str, dictionary: dict[str, str] | None) -> tuple[str, list[dict]]:
    """낱말 앞부분이 사전의 방언 낱말과 소리가 거의 같으면 사전 낱말로 바꾼다 (맨누리는 → 메누리는).

    두 음절 이상, 띄어쓰기 없는 사전 낱말만 쓰고, 이미 표준어(사전의 뜻 쪽)인 낱말은 건드리지 않는다.
    """
    keys = [k for k in (dictionary or {}) if " " not in k and _syllables(k) >= 2 and _syllables(k) == len(k)]
    standard_words = set((dictionary or {}).values())
    words, fixes = text.split(), []
    for i, word in enumerate(words):
        best = None
        for key in keys:
            head = word[:len(key)]
            if head == key or head in standard_words or _syllables(head) != len(key):
                continue
            if to_jamo(head[0])[:2].translate(_MERGED_VOWELS) != to_jamo(key[0])[:2].translate(_MERGED_VOWELS):
                continue  # 첫 음절의 초성·모음이 다르면 다른 낱말 (당긴다 ↛ 댕긴다, 맨우리 → 메누리 는 허용)
            score = _merged_similarity(head, key)
            if score >= SNAP_THRESHOLD and (best is None or score > best[0]):
                best = (score, key, head)
        if best:
            words[i] = best[1] + word[len(best[2]):]
            fixes.append({"from": word, "to": words[i]})
    return " ".join(words), fixes


# 발음이 어눌한 화자의 말을 STT 가 상황 낱말(보건소, 기초연금 …)과 소리만 조금 다르게 적은 경우를 되돌리는 기준.
# 세 음절 이상 낱말만 쓴다: 두 음절은 비슷한 소리의 다른 낱말이 너무 많다 (독감 ↔ 독간 ↔ 똑같).
# 실측: 보건서↔보건소 0.86, 기초연극↔기초연금 0.90, 예방전종↔예방접종 0.91 / 거부: 보건복지↔보건지소 0.74
VOCAB_SNAP_THRESHOLD = 0.8
VOCAB_MIN_SYLLABLES = 3
# 낱말 앞부분만 상황 낱말과 맞출 때 뒤에 붙어도 되는 것: 조사·짧은 어미. 그 밖이면 다른 낱말의 일부로 본다
# (실측: '보건복지' 앞 세 음절 '보건복' 이 '보건소' 와 0.86 이라 '보건소지' 로 바뀌던 것을 막음)
_TRAILING_PARTICLES = {
    "은", "는", "이", "가", "을", "를", "에", "에서", "에는", "에도", "에선", "으로", "로", "도", "만", "의", "와", "과",
    "하고", "랑", "이랑", "까지", "부터", "한테", "께", "이나", "나", "요", "이요", "예요", "이에요", "에요",
}


def snap_to_vocabulary(text: str, vocabulary) -> tuple[str, list[dict]]:
    """낱말(또는 낱말 + 조사)이 상황 낱말과 (헷갈리기 쉬운 소리를 같게 볼 때) 거의 같으면 그 낱말로 바꾼다 (보건서에 → 보건소에).

    첫 음절의 초성·모음이 다르면 다른 낱말로 보고, 이미 상황 낱말인 낱말은 건드리지 않는다.
    맞게 적힌 말도 걸릴 수 있으므로(진료가 → 진료과) 보정에서는 바꾼 문장이 아니라 바꿀 후보(fixes)만 LLM 에 알려 준다.
    """
    keys = sorted({k for k in (vocabulary or ()) if " " not in k and _syllables(k) >= VOCAB_MIN_SYLLABLES
                   and _syllables(k) == len(k)}, key=len, reverse=True)
    words, fixes = text.split(), []
    for i, word in enumerate(words):
        if any(word.startswith(k) for k in keys):
            continue
        best = None
        for key in keys:
            head = word[:len(key)]
            if _syllables(head) != len(key):
                continue
            rest = _strip(word[len(key):])
            if rest and rest not in _TRAILING_PARTICLES:
                continue
            if to_jamo(head[0])[:2].translate(_CONFUSABLE) != to_jamo(key[0])[:2].translate(_CONFUSABLE):
                continue
            score = lenient_similarity(head, key)
            if score >= VOCAB_SNAP_THRESHOLD and (best is None or score > best[0]):
                best = (score, key, head)
        if best:
            words[i] = best[1] + word[len(best[2]):]
            fixes.append({"from": word, "to": words[i]})
    return " ".join(words), fixes

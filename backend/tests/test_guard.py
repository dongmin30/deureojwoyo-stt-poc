from app.guard import guard_correction, sound_similarity
from app.llm import LLMProvider

JEOLLA_RAW = "그 집 맨누리는 아침 진하그로 집안 어른들께 문안인사를 드리고 얼굴도 동구시리한 거에 아주 복시롭게 생겼더라"


def test_sound_similarity_orders_plausible_fixes_above_fabrications():
    assert sound_similarity("문나", "뭇나") > 0.7
    assert sound_similarity("맨누리", "할아버지") < 0.5
    assert sound_similarity("진하그로", "일찍") < 0.5


def test_guard_keeps_similar_sounding_fixes_and_spacing():
    assert guard_correction("오늘 복번 8시 뉴스", "오늘 못 본 8시 뉴스") == ("오늘 못 본 8시 뉴스", [])
    assert guard_correction("밥 문나? 오늘", "밥 뭇나? 오늘")[0] == "밥 뭇나? 오늘"
    assert guard_correction("정구 지는 언제", "정구지는 언제")[0] == "정구지는 언제"


def test_guard_rejects_fabricated_and_dropped_words():
    # 실제 사례: 7.8B LLM 이 '맨누리→할아버지' 로 바꾸고 '아주 복시롭게' 를 빼먹음
    text, rejected = guard_correction(
        JEOLLA_RAW, "그 집 할아버지는 아침 일찍 집안 어른들께 문안 인사를 드리고 얼굴이 둥글둥글하게 생겼더라"
    )
    assert text == "그 집 맨누리는 아침 진하그로 집안 어른들께 문안 인사를 드리고 얼굴도 동구시리한 거에 아주 복시롭게 생겼더라"
    assert {r["to"] for r in rejected} >= {"할아버지는", "일찍"}


def test_guard_rejects_syllable_inflation_and_insertions():
    assert guard_correction("간주 나오면 넘겨줘", "간호사 나오면 넘겨줘")[0] == "간주 나오면 넘겨줘"
    assert guard_correction("병원 가요", "병원 빨리 가요")[0] == "병원 가요"


def test_guard_accepts_dictionary_backed_replacement():
    assert guard_correction("정구지 심어요", "부추 심어요", {"정구지": "부추"})[0] == "부추 심어요"


class _ScriptedLLM(LLMProvider):
    def __init__(self, *outputs):
        self.outputs, self.calls = list(outputs), []

    def complete(self, system, messages, max_tokens=1024, temperature=None):
        self.calls.append(system)
        return self.outputs.pop(0)


def test_correct_regenerates_standard_from_guarded_text_when_llm_fabricates():
    llm = _ScriptedLLM(
        '{"dialect_text": "그 집 할아버지는 아침 일찍 집안 어른들께 문안 인사를 드리고 얼굴이 둥글둥글하게 생겼더라",'
        ' "standard_text": "그 집 할아버지는 아침 일찍 집안 어른들께 인사를 드리고 얼굴이 둥글둥글하게 생겼더라"}',
        '{"standard_text": "그 집 맏며느리는 아침 진지하고로 집안 어른들께 문안 인사를 드리고 얼굴도 동그스름한 게 아주 복스럽게 생겼더라"}',
    )
    r = llm.correct(JEOLLA_RAW, is_elderly=True, region_name="전라도", context="", dictionary="- 맨누리 → 맏며느리")
    assert "할아버지" not in r["dialect_text"] and "할아버지" not in r["standard_text"]
    assert "복스럽게" in r["standard_text"]
    assert len(llm.calls) == 2 and r["rejected"]


def test_correct_falls_back_to_dictionary_when_standard_drops_content():
    llm = _ScriptedLLM('{"dialect_text": "밥 뭇나 오늘 병원 예약 할라카는데", "standard_text": "밥"}')
    r = llm.correct("밥 문나 오늘 병원 예약 할라카는데", is_elderly=True, region_name="경상도", context="",
                    dictionary="- 뭇나 → 먹었니")
    assert r["dialect_text"] == "밥 뭇나 오늘 병원 예약 할라카는데"
    assert r["standard_text"] == "밥 먹었니 오늘 병원 예약 할라카는데"


def test_standardization_guard_rejects_invented_standard_but_keeps_plausible_one():
    from app.guard import guard_standardization

    dialect = "그 집 맨누리는 아침 문안 인사를 드리고 얼굴도 아주 복시롭게 생겼더라"
    invented = "그 집 마당은 아침 문안 인사를 드리고 얼굴이 밝고 예쁘게 생겼더라"
    plausible = "그 집 맏며느리는 아침 문안 인사를 드리고 얼굴도 아주 복스럽게 생겼더라"
    guarded, rejected = guard_standardization(dialect, invented)
    assert not any(w in guarded for w in ("마당", "밝고", "예쁘게"))  # 지어낸 낱말은 모두 거부
    assert "맨누리는" in guarded and "복시롭게" in guarded and len(rejected) == 3
    assert guard_standardization(dialect, plausible) == (plausible, [])
    # 사전에 있는 방언 낱말은 LLM 의 표준어 표현을 그대로 채택
    assert guard_standardization("밥 뭇나", "밥 먹었어요?", {"뭇나": "먹었니"})[0] == "밥 먹었어요?"


def test_standardization_accepts_llm_rendering_for_misspelled_dictionary_word():
    from app.guard import guard_standardization

    # turbo STT 는 '뭇나' 를 '문나' 로 적는다 → 사전 낱말과 소리가 같으면 LLM 의 표준어를 채택
    assert guard_standardization("밥 문나 오늘", "밥 먹었어요? 오늘", {"뭇나": "먹었니"})[0] == "밥 먹었어요? 오늘"
    # 사전과 상관없는 낱말을 지어낸 경우는 여전히 거부
    assert guard_standardization("아침 진학으로 인사", "아침 친절하게 인사", {"뭇나": "먹었니"})[0] == "아침 진학으로 인사"


def test_snap_to_dictionary_restores_misheard_dialect_words():
    from app.guard import snap_to_dictionary

    entries = {"메누리": "며느리", "어데": "어디", "배차": "배추"}
    # 실제 사례: turbo STT 가 경상도 '메누리' 를 '맨우리', 전라도 녹음을 '맨누리' 로 적음
    assert snap_to_dictionary("우리 맨우리는 착해가", entries)[0] == "우리 메누리는 착해가"
    assert snap_to_dictionary("그 집 맨누리는 아침", entries)[0] == "그 집 메누리는 아침"
    assert snap_to_dictionary("어대 가면 되노", entries)[0] == "어데 가면 되노"
    # 첫 소리가 다른 낱말, 이미 표준어인 낱말은 건드리지 않는다
    assert snap_to_dictionary("어제 배추 사러 어디 갔노", entries) == ("어제 배추 사러 어디 갔노", [])


def test_guard_rejects_flipped_negation():
    from app.guard import guard_standardization

    # 실제 사례: 7.8B LLM 이 표준어 문장에서 '없습니다' 를 '있습니다' 로 바꿈 (소리는 비슷해 유사도만으로는 통과)
    text = "안 그러면 효과가 없습니다."
    assert guard_standardization(text, "안 그러면 효과가 있습니다.")[0] == text
    assert guard_correction("약 안 먹었다", "약 먹었다")[0] == "약 안 먹었다"


def test_guard_keeps_dictionary_dialect_word_in_dialect_text():
    # 실제 사례: '배차'(배추의 방언) 를 LLM 이 '배치' 로 바꿈 → 사전 낱말은 그대로 둔다
    assert guard_correction("배차 한 포기", "배치 한 포기", {"배차": "배추"})[0] == "배차 한 포기"
    assert guard_correction("배차 한 포기", "배추 한 포기", {"배차": "배추"})[0] == "배추 한 포기"


def test_correct_snaps_before_llm_and_standardizes_with_dictionary():
    llm = _ScriptedLLM('{"dialect_text": "우리 메누리는 착해가", "standard_text": "우리 며느리는 착해서"}')
    r = llm.correct("우리 맨우리는 착해가", is_elderly=True, region_name="경상도", context="",
                    dictionary="- 메누리 → 며느리")
    assert r["dialect_text"] == "우리 메누리는 착해가"
    assert r["standard_text"] == "우리 며느리는 착해서"


def test_dictionary_word_does_not_license_extra_words():
    # 실제 사례: '우째해야'(사전: 우째→어떻게) 를 LLM 이 '왜 그러니 어떻게 해야' 로 늘림 → 덧붙인 말은 거부
    raw = "예약할락하는데 우째해야 되는교"
    entries = {"우째": "어떻게"}
    assert guard_correction(raw, "예약할락하는데 왜 그러니 어떻게 해야 되는교", entries)[0] == raw
    assert guard_correction(raw, "예약할락하는데 어떻게해야 되는교", entries)[0] == "예약할락하는데 어떻게해야 되는교"


def test_guard_judges_multi_word_span_by_changed_part_only():
    # 실제 사례: '시간을 맞춰와' 를 LLM 이 '시간 맞춰 먹었니' 로 바꿈. 구간 전체는 0.67 로 비슷해 보이지만 바뀐 곳은 와 → 먹었니
    raw = "혈압 약은 시간을 맞춰와 챙겨 드셔야지 안 그러면 효과가 없습니다."
    entries = {"뭇나": "먹었니", "와": "왜"}
    text, rejected = guard_correction(raw, "혈압 약은 시간 맞춰 먹었니 챙겨 드셔야지 안 그러면 효과가 없습니다.", entries)
    assert text == raw and rejected
    assert guard_correction("오늘 복번 8시", "오늘 못 본 8시")[0] == "오늘 못 본 8시"


def test_single_syllable_dictionary_word_matches_whole_word_only():
    from app.guard import guard_standardization
    from app.llm import dict_substitute

    entries = {"와": "왜"}
    assert dict_substitute("와 그라노", entries) == "왜 그라노"
    assert dict_substitute("시간을 맞춰와 사과와 배", entries) == "시간을 맞춰와 사과와 배"
    # '맞춰와' 속 '와' 를 사전 근거로 삼아 표준어 의역을 받아들이지 않는다
    assert guard_standardization("시간을 맞춰와", "시간 맞춰 먹었습니까", entries)[0] == "시간을 맞춰와"


def test_standardization_must_keep_dictionary_word_meaning():
    from app.guard import guard_standardization

    # 실제 사례: '무사'(=왜) 가 든 구간을 LLM 이 '왜' 없이 표준어로 바꿈 → 뜻이 빠졌으므로 원문 유지
    dialect = "요번 추석때도 무사 오지 말라고 얘기했잖아예"
    entries = {"무사": "왜", "예": "네"}
    assert "무사" in guard_standardization(dialect, "이번 추석에도 오지 말라고 얘기했잖아요.", entries)[0]
    assert guard_standardization(dialect, "이번 추석에도 왜 오지 말라고 얘기했잖아요.", entries)[0] == "이번 추석에도 왜 오지 말라고 얘기했잖아요."

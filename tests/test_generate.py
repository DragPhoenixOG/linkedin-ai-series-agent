"""The write -> edit -> lint retry loop."""

from __future__ import annotations

from agent.config import Config
from agent.generate import generate_post
from agent.lint import LintLimits, lint_post
from conftest import CLEAN_POST
from fakes import FakeLLM, seq
from test_writer_editor import EMPTY_TEMPLATE, brief

NO_EDITS = {"edits": []}
BAD_POST = CLEAN_POST.replace("boring engineering", "robust engineering")


def review(score: int, rewrite: str, humour: int = 0, ai: list | None = None) -> dict:
    return {
        "human_score": score,
        "humour_score": humour,
        "ai_sounding": ai or [],
        "fact_problems": [],
        "rule_problems": [],
        "verdict": "v",
        "rewrite": rewrite,
    }


def test_passes_first_time() -> None:
    llm = FakeLLM({"writer": f"<post>{CLEAN_POST}</post>", "editor": review(9, CLEAN_POST)})
    result = generate_post(llm, Config(), brief())
    assert result.success
    assert len(result.attempts) == 1
    assert result.best.text == CLEAN_POST


def test_low_score_retries_with_feedback() -> None:
    llm = FakeLLM(
        {
            "writer": f"<post>{CLEAN_POST}</post>",
            "editor": seq(
                review(
                    6, CLEAN_POST, ai=[{"sentence": "The plumbing decides", "reason": "slogan"}]
                ),
                review(8, CLEAN_POST),
            ),
        }
    )
    result = generate_post(llm, Config(), brief())
    assert result.success
    assert len(result.attempts) == 2
    second_prompt = [c for c in llm.calls if c["label"] == "writer"][1]["prompt"]
    assert "scored" in second_prompt and "6/10" in second_prompt
    assert '"The plumbing decides" (slogan)' in second_prompt
    assert CLEAN_POST.splitlines()[0] in second_prompt  # previous version is passed back


def test_the_editor_rewrite_is_never_posted() -> None:
    invented = "I spent last month watching three teams ship agents. " + CLEAN_POST
    llm = FakeLLM({"writer": f"<post>{CLEAN_POST}</post>", "editor": review(9, invented)})
    result = generate_post(llm, Config(), brief())
    assert result.success
    assert result.best.text == CLEAN_POST


def test_a_failing_draft_is_not_rescued_by_a_clean_rewrite() -> None:
    llm = FakeLLM(
        {
            "writer.fix": NO_EDITS,  # nothing applies: fall back to a full revision
            "writer": seq(f"<post>{BAD_POST}</post>", f"<post>{CLEAN_POST}</post>"),
            "editor": review(9, CLEAN_POST),
        }
    )
    result = generate_post(llm, Config(), brief())
    assert not result.attempts[0].passed
    assert any("banned_phrase" in p for p in result.attempts[0].problems)
    assert result.success and result.best.number == 2


def test_lint_failure_feeds_back_rule() -> None:
    llm = FakeLLM(
        {
            "writer.fix": NO_EDITS,  # nothing applies: fall back to a full revision
            "writer": seq(f"<post>{BAD_POST}</post>", f"<post>{CLEAN_POST}</post>"),
            "editor": seq(review(9, BAD_POST), review(9, CLEAN_POST)),
        }
    )
    result = generate_post(llm, Config(), brief())
    assert result.success
    assert len(result.attempts) == 2
    second_prompt = [c for c in llm.calls if c["label"] == "writer"][1]["prompt"]
    assert "banned_phrase" in second_prompt and "robust" in second_prompt


def test_humorous_post_needs_humour_score() -> None:
    llm = FakeLLM(
        {
            "writer": f"<post>{CLEAN_POST}</post>",
            "editor": seq(review(9, CLEAN_POST, humour=5), review(9, CLEAN_POST, humour=8)),
        }
    )
    result = generate_post(llm, Config(), brief(tone="humorous"))
    assert result.success
    assert len(result.attempts) == 2
    assert "actually funny" in result.attempts[0].problems[0]


def test_gives_up_after_max_attempts_and_returns_best() -> None:
    llm = FakeLLM(
        {
            "writer": f"<post>{BAD_POST}</post>",
            "editor": seq(
                review(5, BAD_POST),
                review(7, BAD_POST),
                review(6, BAD_POST),
                review(6, BAD_POST),
                review(5, BAD_POST),
            ),
        }
    )
    result = generate_post(llm, Config(), brief())
    assert not result.success
    assert len(result.attempts) == Config().max_attempts == 5
    assert result.best.number == 2  # same lint problems, highest editor score
    assert any("banned_phrase" in p for p in result.best.problems)


def test_unsupported_claims_force_another_round_even_with_a_good_score() -> None:
    invented = review(9, CLEAN_POST) | {
        "fact_problems": ["'We broke our test data' is not in the author facts."]
    }
    llm = FakeLLM(
        {
            "writer.fix": NO_EDITS,  # nothing applies: fall back to a full revision
            "writer": f"<post>{CLEAN_POST}</post>",
            "editor": seq(invented, review(9, CLEAN_POST)),
        }
    )
    result = generate_post(llm, Config(), brief())
    assert result.success
    assert len(result.attempts) == 2
    assert "unsupported claim" in result.attempts[0].problems[0]
    second_prompt = [c for c in llm.calls if c["label"] == "writer"][1]["prompt"]
    assert "not in the author facts" in second_prompt


def test_incomplete_review_is_reported_as_such() -> None:
    llm = FakeLLM(
        {
            "writer": f"<post>{CLEAN_POST}</post>",
            "editor": seq(EMPTY_TEMPLATE, review(9, CLEAN_POST)),
            "editor.retry": EMPTY_TEMPLATE,
        }
    )
    result = generate_post(llm, Config(), brief())
    assert result.success
    assert result.attempts[0].problems == ["The editor returned an incomplete review (no scores)."]


def test_a_note_that_nothing_is_wrong_does_not_block_a_good_post() -> None:
    fine = review(8, CLEAN_POST) | {
        "fact_problems": ["No factual problems found; the reference is correctly cited."]
    }
    llm = FakeLLM({"writer": f"<post>{CLEAN_POST}</post>", "editor": fine})
    result = generate_post(llm, Config(), brief())
    assert result.success
    assert len(result.attempts) == 1


def test_editor_sees_the_code_checks_for_the_exact_text() -> None:
    llm = FakeLLM(
        {
            "writer.fix": NO_EDITS,  # nothing applies: fall back to a full revision
            "writer": seq(f"<post>{BAD_POST}</post>", f"<post>{CLEAN_POST}</post>"),
            "editor": review(9, ""),
        }
    )
    generate_post(llm, Config(), brief())
    first, second = [c["prompt"] for c in llm.calls if c["label"] == "editor"]
    words = lint_post(CLEAN_POST, LintLimits.from_config(Config()), []).word_count
    assert "robust" in first and "Banned phrase" in first
    assert f"The draft has {words} words" in second
    assert "Nothing: all checks passed." in second


def test_a_nearly_there_post_only_gets_its_flagged_sentence_replaced() -> None:
    bad_sentence = next(line for line in BAD_POST.splitlines() if "robust" in line)
    good_sentence = bad_sentence.replace("robust engineering", "boring engineering")
    llm = FakeLLM(
        {
            "writer": f"<post>{BAD_POST}</post>",
            "editor": review(9, ""),
            "writer.fix": {"edits": [{"find": bad_sentence, "replace": good_sentence}]},
        }
    )
    result = generate_post(llm, Config(), brief())
    assert result.success and len(result.attempts) == 2
    assert result.best.text == CLEAN_POST  # everything else untouched
    assert [c["label"] for c in llm.calls].count("writer") == 1  # no full redraft
    fix_prompt = next(c["prompt"] for c in llm.calls if c["label"] == "writer.fix")
    assert "banned_phrase" in fix_prompt and bad_sentence in fix_prompt


def test_low_scores_still_get_a_full_revision() -> None:
    llm = FakeLLM(
        {
            "writer": seq(f"<post>{BAD_POST}</post>", f"<post>{CLEAN_POST}</post>"),
            "editor": seq(review(6, ""), review(9, "")),
        }
    )
    result = generate_post(llm, Config(), brief())
    assert result.success
    assert "writer.fix" not in [c["label"] for c in llm.calls]


def test_a_near_miss_on_the_last_draft_still_gets_its_fix() -> None:
    bad_sentence = next(line for line in BAD_POST.splitlines() if "robust" in line)
    good_sentence = bad_sentence.replace("robust engineering", "boring engineering")
    llm = FakeLLM(
        {
            "writer": f"<post>{BAD_POST}</post>",
            # Low scores on the first four drafts, then a pass on everything but one sentence.
            "editor": seq(*[review(6, "")] * 4, review(9, "")),
            "writer.fix": {"edits": [{"find": bad_sentence, "replace": good_sentence}]},
        }
    )
    result = generate_post(llm, Config(), brief())
    assert result.success
    assert len(result.attempts) == 6  # 5 drafts + 1 fix round
    assert result.best.text == CLEAN_POST


def test_fix_rounds_are_capped() -> None:
    llm = FakeLLM(
        {
            "writer": f"<post>{BAD_POST}</post>",
            "editor": review(9, ""),
            # The "fix" keeps the banned word, so it never passes.
            "writer.fix": lambda req: {"edits": [{"find": "robust", "replace": "robust"}]},
        }
    )
    result = generate_post(llm, Config(), brief())
    assert not result.success
    labels = [c["label"] for c in llm.calls if c["label"].startswith("writer")]
    kinds = ["fix" if label == "writer.fix" else "draft" for label in labels]
    # At most 2 fixes in a row on one draft, 5 in all, then the remaining full drafts.
    assert kinds == ["draft", "fix", "fix", "draft", "fix", "fix", "draft", "fix", "draft", "draft"]
    assert len(result.attempts) == 5 + 5


def test_a_slightly_short_post_gets_a_sentence_fix_not_a_redraft() -> None:
    first = CLEAN_POST.splitlines()[0]
    short = "\n".join(line for line in CLEAN_POST.splitlines() if line and line != first)
    llm = FakeLLM(
        {
            "writer": f"<post>{short}</post>",
            "editor": review(9, ""),
            "writer.fix": {
                "edits": [
                    {
                        "find": short.splitlines()[0],
                        "replace": first + "\n\n" + short.splitlines()[0],
                    }
                ]
            },
        }
    )
    result = generate_post(llm, Config(min_words=len(short.split()) + 1), brief())
    assert any("length" in p for p in result.attempts[0].problems)
    assert [c["label"] for c in llm.calls].count("writer") == 1
    assert "writer.fix" in [c["label"] for c in llm.calls]


def test_extra_em_dashes_become_commas_before_anything_is_checked() -> None:
    first = CLEAN_POST.splitlines()[0]
    dashed = CLEAN_POST.replace(first, first.rstrip(".") + " \u2014 twice \u2014 really.", 1)
    llm = FakeLLM({"writer": f"<post>{dashed}</post>", "editor": review(9, "")})
    result = generate_post(llm, Config(), brief())
    assert result.success
    assert "\u2014" not in result.best.text and ", twice, really." in result.best.text
    assert "\u2014" not in llm.calls[1]["prompt"].split("<draft>")[1]  # the editor saw commas


def test_model_artifacts_are_removed_before_anything_is_checked() -> None:
    wrapped = f"Here's the post for LinkedIn:\n\n{CLEAN_POST.replace('boring', '*boring*', 1)}"
    llm = FakeLLM({"writer": f"<post>{wrapped}</post>", "editor": review(9, "")})
    result = generate_post(llm, Config(), brief())
    assert result.success and result.best.text == CLEAN_POST
    assert "Here's the post" not in llm.calls[1]["prompt"]  # the editor saw the cleaned text


def test_the_fix_prompt_knows_the_word_count_and_keeps_meaning() -> None:
    bad_sentence = next(line for line in BAD_POST.splitlines() if "robust" in line)
    good_sentence = bad_sentence.replace("robust engineering", "boring engineering")
    llm = FakeLLM(
        {
            "writer": f"<post>{BAD_POST}</post>",
            "editor": review(9, ""),
            "writer.fix": {"edits": [{"find": bad_sentence, "replace": good_sentence}]},
        }
    )
    generate_post(llm, Config(), brief())
    fix_prompt = next(c["prompt"] for c in llm.calls if c["label"] == "writer.fix")
    words = lint_post(BAD_POST, LintLimits.from_config(Config()), []).word_count
    assert f"The post has {words} words" in fix_prompt and "between 120 and 250" in fix_prompt
    assert "Never just delete the" in fix_prompt


def test_straight_posts_can_have_their_own_pass_mark() -> None:
    config = Config(min_editor_score=8, min_editor_score_straight=7)
    llm = FakeLLM({"writer": f"<post>{CLEAN_POST}</post>", "editor": review(7, CLEAN_POST)})
    result = generate_post(llm, config, brief(tone="straight"))
    assert result.success and len(result.attempts) == 1


def test_humorous_posts_keep_the_main_pass_mark() -> None:
    config = Config(min_editor_score=8, min_editor_score_straight=7)
    llm = FakeLLM(
        {
            "writer": f"<post>{CLEAN_POST}</post>",
            "editor": seq(review(7, CLEAN_POST, humour=8), review(8, CLEAN_POST, humour=8)),
        }
    )
    result = generate_post(llm, config, brief(tone="humorous"))
    assert result.success and len(result.attempts) == 2
    assert "7/10; needs 8" in result.attempts[0].problems[0]


def test_a_lower_straight_pass_mark_still_blocks_unsupported_claims_and_lint() -> None:
    config = Config(min_editor_score=8, min_editor_score_straight=7)
    claims = review(7, CLEAN_POST) | {"fact_problems": ["Invented a team story"]}
    llm = FakeLLM({"writer": f"<post>{BAD_POST}</post>", "editor": claims, "writer.fix": NO_EDITS})
    result = generate_post(llm, config, brief(tone="straight"))
    assert not result.success
    problems = " ".join(result.best.problems)
    assert "unsupported claim" in problems and "banned" in problems.lower()

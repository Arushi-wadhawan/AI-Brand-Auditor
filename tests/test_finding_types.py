from auditor.finding_types import AI_TASKS, FINDING_TYPES, TECHNICAL_CHECKS, type_for


def test_fifteen_types_with_valid_scores():
    assert len(FINDING_TYPES) == 15
    for t in FINDING_TYPES.values():
        assert t.area in ("access", "understand", "cite")
        assert 1 <= t.severity <= 3 and 1 <= t.effort <= 3
        assert t.done_when


def test_spec_names_eight_full_templates():
    assert sum(t.template == "full" for t in FINDING_TYPES.values()) == 8


def test_every_check_and_task_maps_to_a_type_except_page_type():
    for name in TECHNICAL_CHECKS + AI_TASKS:
        if name == "page_type":
            continue
        assert type_for(name)
    assert len(TECHNICAL_CHECKS) == 13 and len(AI_TASKS) == 4


def test_facts_checks_share_one_type():
    assert type_for("facts_in_text") is type_for("facts_numeric")

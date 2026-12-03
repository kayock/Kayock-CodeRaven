from coderaven.ai.als_protocol import (
    is_als_model,
    parse_als_tool_call,
    als_tool_to_investigation,
)


def test_als_model_identity():
    assert is_als_model("als-bryce-q4km")
    assert is_als_model("als-bryce-q4km:latest")
    assert not is_als_model("cr-qwen-coder-7b")
    assert not is_als_model("kayock-whiterabbitneo-7b")


def test_parse_prefers_json_after_think_block():
    text = (
        "<think>example {\"tool\": \"<tool>\", \"args\": {}}</think>\n"
        '{"tool": "search_text", "args": {"query": "execute"}}'
    )
    tool, args, err = parse_als_tool_call(text)
    assert err is None
    assert tool == "search_text"
    assert args.get("query") == "execute" or args.get("target") == "execute"


def test_parse_native_als_tool_not_openai():
    text = '{"tool": "search_text", "args": {"target": "subprocess"}}'
    tool, args, err = parse_als_tool_call(text)
    assert err is None
    assert tool == "search_text"
    assert args["target"] == "subprocess"


def test_unknown_als_tool_refused():
    tool, args, err = parse_als_tool_call(
        '{"tool": "bash", "args": {"cmd": "rm -rf /"}}')
    assert tool == "bash"
    assert err and "allowlist" in err


def test_als_search_query_alias_maps_to_target():
    req = als_tool_to_investigation("search_text", {"query": "SQL execute"})
    assert req["operation"] == "search_text"
    assert req["target"] == "SQL execute"


def test_als_maps_to_investigation_request():
    req = als_tool_to_investigation(
        "read_range", {"path": "db.py", "start_line": 1, "end_line": 20})
    assert req["operation"] == "read_range"
    assert req["path"] == "db.py"
    assert als_tool_to_investigation("report", {"findings": []}) is None


def test_compact_followups_are_optional_and_allowlisted():
    from coderaven.ai.compact_schemas import CompactBatchResponse

    ok = CompactBatchResponse.model_validate({
        "findings": [], "examined": [], "summary": "none",
        "followups": [{"operation": "search_text", "target": "execute"}],
    })
    assert ok.followups[0].operation == "search_text"
    try:
        CompactBatchResponse.model_validate({
            "findings": [], "examined": [], "summary": "x",
            "followups": [{"operation": "bash", "target": "x"}],
        })
        raise AssertionError("shell followup must be refused")
    except Exception as exc:
        assert "operation" in str(exc).lower() or "bash" in str(exc)


def test_als_loop_does_not_cap_generation_at_1024():
    import inspect

    from coderaven.agents.base import Agent

    src = inspect.getsource(Agent._analyze_batch_als)
    # the standing ALS generation budget is the provider budget (4096), not
    # a hidden 1024 cap (job 56: 7x1024 think-fill, zero tools)
    assert "max_tokens=1024" not in src
    assert "complete(transcript, max_tokens=1024)" not in src
    # normal steps pass max_tokens=None — the provider's configured budget
    assert "max_tokens=2048 if think_exhausted else None" in src
    # P2.2: reasoning-channel exhaustion must be DETECTED and handled with
    # an explicit JSON-only retry, never seven silent think fills
    assert "think_exhausted" in src
    assert "json_only_instruction" in src


def test_als_json_only_retry_budget_is_bounded_not_silent():
    """P2.2 regression: the post-exhaustion retry stays inside the provider
    generation budget until exhaustion is DETECTED; the JSON-only retry is
    bounded (2048) so a stuck model cannot burn another 4096-token think
    fill at CPU pace."""
    import inspect

    from coderaven.agents.base import Agent

    src = inspect.getsource(Agent._analyze_batch_als)
    assert "consecutive_no_tool >= 2" in src


def test_als_instruction_asks_for_post_think_json():
    from coderaven.ai.als_protocol import ALS_INSTRUCTION

    assert "thinking" in ALS_INSTRUCTION.lower()
    assert '{"tool"' in ALS_INSTRUCTION or '"tool"' in ALS_INSTRUCTION

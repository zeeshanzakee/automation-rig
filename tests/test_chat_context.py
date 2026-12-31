"""RIG-0002.6 · deterministic retrieval boundaries, no providers or network."""
from dataclasses import replace
import json
import os
import pytest
from engine import adam_chat as chat, chat_context as ctx

pytestmark = pytest.mark.unit


def make(key="RIG-0024.24", ref="backlog.json#20.24", **fields):
    return ctx.project(dict(id=key, status="proposed", **fields), "alpha", ref, "b"*64, chat.safe)


def compile_rows(rows, text, memory=()):
    mode, hits = ctx.select(rows, text)
    return ctx.compile_input("alpha", text, chat.address(text), memory, mode, hits, chat.safe)


@pytest.mark.parametrize("length", [719,720,721])
def test_complete_atom_crosses_old_boundary(length):
    base = dict(id="RIG-0024.24",status="proposed",acceptance_criteria=[""])
    criterion = "界"*(length-len(json.dumps(base)))
    row = make(acceptance_criteria=[criterion])
    assert len(row.text.encode()) <= 720 and json.loads(row.text)["id"] == row.source_id
    assert criterion not in row.text
    data,meta = compile_rows([row],"@Mary RIG-0024.24 criteria")
    assert json.loads(data["sources"][0]["text"])["included"][ctx.AC] == [criterion]
    assert meta[0]["partial"] is False


def test_lexical_search_sees_only_safe_projection():
    row = make(acceptance_criteria=["Freshness constraint " + "å"*360],
               required_tests=["checkpointfailure"],exclusions=["password=private"],
               implementation_grants=["invisible"], required_permissions=[{"private":"host"}])
    assert "private" not in row.projection and "Freshness" not in row.text
    assert make(acceptance_criteria=["password=private"]) is None
    assert make(description="api-key: unsafe") is None
    assert ctx.select([row],"invisible") == (None,[])
    for term in ("Freshness","checkpointfailure"):
        query = "@Khwarizmi " + term
        data,metadata = compile_rows([row],query)
        assert data["retrieval"] == "keyword" and term in data["sources"][0]["text"]
        assert compile_rows([row],query) == (data,metadata)
        assert metadata[0]["partial"]


def test_exact_mentions_resolve_unique_authorised_records_only():
    rows = [make(f"RIG-0024.{n}",f"backlog.json#20.{n}") for n in (2,24,3,4,5)]
    mode,selected = ctx.select(rows,"@Mary compare rig-0024.24, RIG-0024.2 and RIG-0024.24.")
    assert mode == "exact" and selected == [rows[1],rows[0]]
    assert ctx.select(rows,"What about backlog.json#20.24?") == ("exact",[rows[1]])
    assert ctx.select(rows,"elsewhere/backlog.json#20.24") == ("unresolved",[])
    assert ctx.select(rows,"RIG-0024.240") == ("unresolved",[])
    assert ctx.select(rows+[make("rig-0024.24","other")],"RIG-0024.24") == ("unresolved",[])
    with pytest.raises(ValueError,match="at_most_four"):
        ctx.select(rows," ".join(row.source_id for row in rows))
    with pytest.raises(ValueError,match="duplicate"):
        ctx.validate([rows[0],rows[0]],"alpha",chat.safe)
    with pytest.raises(ValueError,match="wrong_scope"):
        compile_rows([replace(rows[0],scope="beta")],"RIG-0024.2")
    with pytest.raises(ValueError,match="projection_changed"):
        compile_rows([replace(rows[0],projection="{}")],"RIG-0024.2")


def test_whole_criterion_paging_and_byte_limits():
    criteria = ["%d " % n + 'quote"\\\nΩ'*70 for n in range(20)]
    row = make(acceptance_criteria=criteria)
    restored = []
    while len(restored)<len(criteria):
        message = "@Noah RIG-0024.24 criteria from "+str(len(restored)+1)
        data,metadata = compile_rows([row], message, ["ä"*390]*8)
        assert ctx.size(data) <= 10500 and ctx.size(data["memory"]) <= 2000
        assert len(data["sources"]) == 1 and ctx.size(data["sources"]) <= 6000
        current = json.loads(data["sources"][0]["text"])
        assert current["partial"] and current["omitted"][ctx.AC]["start"] == len(restored)
        restored.extend(current["included"][ctx.AC])
        assert metadata[0]["ranges"][ctx.AC][1] == len(restored)
    assert restored == criteria
    for value in ("0","21","100000","-2","../bad"):
        with pytest.raises(ValueError,match="index_out_of_range"):
            compile_rows([row],"RIG-0024.24 criteria from "+value)
    with pytest.raises(ValueError,match="narrow_source"):
        compile_rows([make(acceptance_criteria=["x"*6100])],"RIG-0024.24 criteria")
    with pytest.raises(ValueError,match="message_too_large"):
        compile_rows([row],"😀"*3000)


def test_explicit_request_overrides_role_and_rejects_unsafe_memory():
    row=make(acceptance_criteria=["c"*4500],required_tests=["t"*1800],expected_evidence=["independent"])
    data,_=compile_rows([row],"@Mary RIG-0024.24 tests")
    sent=json.loads(data["sources"][0]["text"])
    assert sent["included"]["required_tests"] == ["t"*1800] and sent["partial"]
    assert sent["omitted"][ctx.AC]["end"] == 0
    with pytest.raises(ValueError,match="unsafe"):
        compile_rows([row],"RIG-0024.24",["secret: should never pass"])
    with pytest.raises(ValueError,match="too_large"):
        ctx.measure(dict(input=data,context_refs=[],reason="review",edit_scope=[],operation="interpret",
                         budget={"max_local_context_bytes":1}),{})


def test_snapshot_rejects_malformed_and_linked_sources(tmp_path):
    root=tmp_path.resolve()
    home=root/"rig-build"
    home.mkdir()
    path=home/"backlog.json"
    for bad in ('{"items":null}', '{"items":[],"items":[]}', '[{"id":"A"},{"id":"A"}]',
                '[{"id":"A","subtasks":[1]}]',"["+" "*4_000_000+"]"):
        path.write_text(bad)
        with pytest.raises(ValueError):
            chat.documents(root,"rig-build")
    path.write_text('[{"id":"A","title":"Safe"}]')
    rows=chat.documents(root,"rig-build")
    before=rows.document_hashes
    path.write_text('[{"id":"A","title":"Safe","other":"changed"}]')
    after=chat.documents(root,"rig-build")
    assert rows[0].text==after[0].text and before != after.document_hashes
    extra=home/"copy"
    os.link(path,extra)
    with pytest.raises(ValueError,match="unsafe_source"):
        chat.documents(root,"rig-build")
    path.unlink()
    path.symlink_to(extra)
    with pytest.raises(ValueError,match="linked_source"):
        chat.documents(root,"rig-build")
    with pytest.raises(ValueError,match="record_limit"):
        make(description="x"*65536)


def test_read_denial_applies_to_specialist(monkeypatch,tmp_path):
    class Store:
        def grant_sets_for(self,**req):
            assert (req["principal"],req["workflow"],req["workspace"]) == ("testing","adam.intake","alpha")
            if req["scope"].get("path","").endswith("backlog.json"):
                return {"agent":[{"effect":"deny"}]}
            return {}
    monkeypatch.setattr(chat.host,"LazyGrantStore",lambda root:Store())
    with pytest.raises(ValueError,match="chat_source_denied"):
        chat.check_reads(tmp_path,"alpha","testing")


def test_names_and_incident_ids_are_not_missing_source_references():
    row = make(title="Owner review")
    rows = [row, make("ITEM-01", "backlog.json#21.1")]
    for message in ("@Aharon Can gpt-6.2-sol handle approval?", "Investigate local delivery local-1234abcdefffffff.",
                    "Plan project test-2026"):
        assert ctx.select(rows, message)[0] != "unresolved"
        assert ctx.select(rows, message+" RIG-0024.24") == ("exact", [row])
    for key in ("ITEM-02", "req-1000", "ADR-500", "nfr-123", "RIG-9999.3"):
        assert ctx.select(rows, key) == ("unresolved", [])


@pytest.mark.parametrize("text", ['{"password":"synthetic"}', "'api_key': 'synthetic'", "Bearer\n12345678"])
def test_screen_raw_strings_before_json_escaping(text):
    assert not chat.safe(text)
    assert not ctx.safe_values(dict(reply="Hello",summary=text,citations=[]),chat.safe)
    assert make(acceptance_criteria=[text]) is None
    row = make(title="Permitted", exclusions=[text])
    assert "exclusions" not in ctx.fields_of(row)
    assert json.loads(row.projection)["withheld"] == ["exclusions"]
    assert "synthetic" not in row.text


def test_current_rig_machine_policy_recovers_all_eight_criteria():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    document = json.loads((root / "rig-build/backlog.json").read_bytes())
    expected, = [s["acceptance_criteria"] for e in document["items"] for s in e.get("subtasks", [])
                 if s["id"] == "RIG-0024.24"]
    text = "@Mary RIG-0024.24 criteria"
    mode, hits = ctx.select(chat.documents(root,"rig-build"), text)
    data, refs = ctx.compile_input("rig-build", text, chat.address(text), [], mode, hits, chat.safe)
    assert mode == "exact" and len(refs) == len(hits) == 1
    assert len(expected) == 8 and refs[0]["source_id"] == "RIG-0024.24"
    assert json.loads(data["sources"][0]["text"])["included"]["acceptance_criteria"] == expected
    assert len(json.dumps(data,ensure_ascii=False,separators=(",",":")).encode()) <= 10500

"""Run metadata (LLM model, inference time, tokens): recorder, validation and report rendering. No AWS access."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from test_workflow import fixture  # noqa: E402
from harness import run_python


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


kit = load("report_kit", "skills/aws-architecture-review/scripts/report_kit.py")
RECORDER = ROOT / "skills/aws-mcp-setup/scripts/run_metadata.py"


def run(*args):
    return run_python(str(RECORDER), *args, capture_output=True, text=True)


class RecorderTests(unittest.TestCase):
    def test_init_add_import_show_and_totals(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "run-metadata.json"
            self.assertEqual(run("init", "--output", str(path), "--model", "model-x", "--client", "kiro-cli").returncode, 0)
            self.assertEqual(run("init", "--output", str(path)).returncode, 1, "existing file is not overwritten without --force")
            self.assertEqual(run("add", "--file", str(path), "--label", "s4", "--inference-seconds", "90", "--input-tokens", "1000", "--output-tokens", "200", "--requests", "3").returncode, 0)
            self.assertEqual(run("add", "--file", str(path), "--label", "empty").returncode, 1, "empty entries need --allow-empty")
            self.assertEqual(run("add", "--file", str(path), "--label", "unknown", "--allow-empty").returncode, 0)
            self.assertEqual(run("add", "--file", str(path), "--label", "bad", "--input-tokens", "-1").returncode, 1)
            stats = Path(temporary) / "stats.json"
            stats.write_text(json.dumps([{"timestamp": "2026-10-20T07:00:00Z", "duration_ms": 1500, "input_tokens": 100, "output_tokens": 50},
                                         {"timestamp": "2026-10-20T09:00:00Z", "duration_ms": 500, "input_tokens": 10, "output_tokens": 5}]))
            imported = run("import-kiro-stats", "--file", str(path), "--stats", str(stats), "--label", "kiro", "--since", "2026-10-20T08:00:00Z")
            self.assertEqual(imported.returncode, 0, imported.stderr)
            self.assertEqual(json.loads(imported.stdout)["requests"], 1)
            meta = kit.load_run_metadata(path)
            self.assertEqual(meta["totals"], {"inference_seconds": 90.5, "input_tokens": 1010, "output_tokens": 205, "requests": 4, "total_tokens": 1215})
            self.assertEqual(meta["models_seen"], ["model-x"])
            self.assertEqual(meta["partial_fields"], ["inference_seconds", "input_tokens", "output_tokens", "requests"])
            shown = run("show", "--file", str(path))
            self.assertEqual(shown.returncode, 0, shown.stderr)
            self.assertIn("1215", shown.stdout)

    def test_loader_rejects_invalid_and_keeps_unknown(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "m.json"
            path.write_text(json.dumps({"schema_version": "1.0", "entries": []}))
            meta = kit.load_run_metadata(path)
            self.assertIsNone(meta["totals"]["total_tokens"])
            self.assertIn(("LLM model", "not recorded"), kit.run_metadata_rows(meta))
            for bad in ({"schema_version": "2.0"}, {"schema_version": "1.0", "model_id": 5},
                        {"schema_version": "1.0", "entries": [{"label": "x", "input_tokens": -3}]},
                        {"schema_version": "1.0", "entries": [{"label": "x", "input_tokens": 1.5}]},
                        {"schema_version": "1.0", "entries": [{"input_tokens": 1}]}):
                path.write_text(json.dumps(bad))
                with self.assertRaises(ValueError):
                    kit.load_run_metadata(path)
            self.assertIsNone(kit.load_run_metadata(None))
            self.assertIn("not recorded", kit.run_metadata_html(None))
            self.assertEqual(kit.fmt_seconds(3725), "1 h 2 min")
            self.assertEqual(kit.fmt_seconds(None), "not recorded")


class ReportIntegrationTests(unittest.TestCase):
    def test_reports_show_provenance_or_not_recorded(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture(root / "03-as-is")
            meta = root / "run-metadata.json"
            run("init", "--output", str(meta), "--model", "model-x", "--client", "test-client")
            run("add", "--file", str(meta), "--label", "all stages", "--inference-seconds", "3725", "--input-tokens", "12345", "--output-tokens", "678", "--requests", "9")
            review = run_python(str(ROOT / "skills/aws-architecture-review/scripts/review.py"), "--as-is", str(root / "03-as-is"),
                                     "--output", str(root / "04"), "--run-metadata", str(meta), capture_output=True, text=True)
            self.assertEqual(review.returncode, 0, review.stderr)
            html = (root / "04/review.html").read_text()
            md = (root / "04/review.md").read_text()
            for page in (html, md):
                self.assertIn("model-x", page)
                self.assertIn("1 h 2 min", page)
                self.assertIn("13,023", page)
            self.assertIn('id="provenance"', html)
            self.assertEqual(json.loads((root / "04/findings.json").read_text())["run_metadata"]["totals"]["total_tokens"], 13023)
            recommend = run_python(str(ROOT / "skills/aws-modernization-pathway/scripts/recommend.py"), "--inventory", str(root / "03-as-is/inventory.json"),
                                        "--findings", str(root / "04/findings.json"), "--workload", "fixture", "--output", str(root / "05"), "--run-metadata", str(meta),
                                       capture_output=True, text=True)
            self.assertEqual(recommend.returncode, 0, recommend.stderr)
            self.assertIn("13,023", (root / "05/recommendations.html").read_text())
            self.assertEqual(json.loads((root / "05/pathways.json").read_text())["run_metadata"]["model_id"], "model-x")
            plain = run_python(str(ROOT / "skills/aws-architecture-review/scripts/review.py"), "--as-is", str(root / "03-as-is"),
                                    "--output", str(root / "04-plain"), capture_output=True, text=True)
            self.assertEqual(plain.returncode, 0, plain.stderr)
            self.assertIn("model not recorded", (root / "04-plain/review.html").read_text())
            self.assertIsNone(json.loads((root / "04-plain/findings.json").read_text())["run_metadata"])


if __name__ == "__main__":
    unittest.main()


class ClientImportTests(unittest.TestCase):
    """Claude Code transcript and Codex rollout importers (formats as documented publicly; fixtures are synthetic)."""

    def test_claude_transcript_dedupes_and_windows(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            usage = {"input_tokens": 100, "cache_read_input_tokens": 5000, "cache_creation_input_tokens": 300, "output_tokens": 40}
            lines = [{"type": "user", "uuid": "u1", "timestamp": "2026-10-20T07:00:00Z", "message": {"content": "secret prompt text"}},
                     {"type": "assistant", "uuid": "a1", "timestamp": "2026-10-20T07:00:05Z", "message": {"id": "m1", "model": "model-a", "usage": usage}},
                     {"type": "assistant", "uuid": "a1", "timestamp": "2026-10-20T07:00:05Z", "message": {"id": "m1", "model": "model-a", "usage": usage}},
                     # the same response's next content block: a new record uuid, the same message id and usage
                     {"type": "assistant", "uuid": "a1b", "timestamp": "2026-10-20T07:00:06Z", "message": {"id": "m1", "model": "model-a", "usage": usage}},
                     {"type": "assistant", "uuid": "a2", "timestamp": "2026-10-20T07:30:00Z", "message": {"id": "m2", "model": "model-a", "usage": {"input_tokens": 1, "output_tokens": 2}}},
                     {"type": "assistant", "uuid": "a3", "timestamp": "2026-10-20T09:00:00Z", "message": {"id": "m3", "model": "model-b", "usage": usage}}]
            transcript = root / "t.jsonl"
            transcript.write_text("\n".join(json.dumps(x) for x in lines) + "\nnot json\n")
            meta = root / "m.json"
            run("init", "--output", str(meta), "--client", "claude-code")
            result = run("import-claude-transcript", "--file", str(meta), "--transcript", str(transcript), "--label", "s", "--since", "2026-10-20T07:00:00Z", "--until", "2026-10-20T08:00:00Z")
            self.assertEqual(result.returncode, 0, result.stderr)
            out = json.loads(result.stdout)
            self.assertEqual((out["requests"], out["models"]), (2, ["model-a"]))
            loaded = kit.load_run_metadata(meta)
            entry = loaded["entries"][0]
            self.assertEqual((entry["input_tokens"], entry["output_tokens"], entry["model_id"]), (5401, 42, "model-a"))
            self.assertEqual(entry["breakdown"]["cache_read_input"], 5000)
            self.assertNotIn("secret prompt text", meta.read_text())
            self.assertIn("cache_read_input 5,000", kit.run_metadata_html(loaded))
            self.assertEqual(run("import-claude-transcript", "--file", str(meta), "--transcript", str(transcript), "--label", "x", "--since", "2027-01-01T00:00:00Z").returncode, 1)

    def test_claude_transcript_includes_subagent_transcripts(self):
        """Sub-agents run as separate sessions under <session>/subagents/; their usage is part of the run."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            usage = {"input_tokens": 10, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 100, "output_tokens": 20}
            main = [{"type": "assistant", "uuid": "a1", "timestamp": "2026-10-20T07:00:05Z", "message": {"id": "m1", "model": "model-a", "usage": usage}}]
            transcript = root / "sess.jsonl"
            transcript.write_text("\n".join(json.dumps(x) for x in main) + "\n")
            subs = root / "sess" / "subagents"
            subs.mkdir(parents=True)
            for n in ("agent-1", "agent-2"):
                (subs / f"{n}.jsonl").write_text(json.dumps({"type": "assistant", "uuid": f"{n}-u", "timestamp": "2026-10-20T07:10:00Z",
                                                            "message": {"id": f"{n}-m", "model": "model-a", "usage": usage}}) + "\n")
            (subs / "agent-1.meta.json").write_text("{}")  # not a transcript
            meta = root / "m.json"
            run("init", "--output", str(meta), "--client", "claude-code")
            out = json.loads(run("import-claude-transcript", "--file", str(meta), "--transcript", str(transcript), "--label", "s").stdout)
            self.assertEqual((out["requests"], out["subagents"], out["subagent_requests"]), (3, 2, 2))
            entry = kit.load_run_metadata(meta)["entries"][0]
            self.assertEqual(entry["input_tokens"], 3 * 1110)
            self.assertEqual(entry["breakdown"]["subagent_input_tokens"], 2 * 1110)
            html = kit.run_metadata_html(kit.load_run_metadata(meta))
            self.assertIn("2 sub-agent session(s) with 2 requests included", html)
            self.assertIn("cache reads 3,000 (90% of input", html)

    def test_codex_rollout_sums_records_and_follows_subagents(self):
        """Per-response token_usage_record rows are summed across the main rollout and the sub-agent rollouts whose
        session_meta names it as parent; nested sub-agents and the next day's folder are followed."""
        with tempfile.TemporaryDirectory() as temporary:
            day = Path(temporary) / "sessions" / "2026" / "10" / "20"
            nxt = Path(temporary) / "sessions" / "2026" / "10" / "21"
            day.mkdir(parents=True); nxt.mkdir(parents=True)

            def record(stamp, rid, inp, cached, out):
                return {"timestamp": stamp, "type": "token_usage_record", "payload": {"response_id": rid, "usage": {
                    "input_tokens": inp, "cached_input_tokens": cached, "cache_write_input_tokens": 5, "output_tokens": out, "reasoning_output_tokens": 1}}}

            def rollout(path, tid, parent, records):
                source = {"subagent": {"thread_spawn": {"parent_thread_id": parent}}} if parent else "cli"
                lines = [{"timestamp": "2026-10-20T07:00:00Z", "type": "session_meta", "payload": {"id": tid, "source": source, "parent_thread_id": parent}},
                         {"timestamp": "2026-10-20T07:00:01Z", "type": "turn_context", "payload": {"model": "model-c"}}] + records
                path.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
            main = day / "rollout-2026-10-20T07-00-00-main.jsonl"
            rollout(main, "main", None, [record("2026-10-20T07:01:00Z", "r1", 1000, 900, 10), record("2026-10-20T07:02:00Z", "r1", 1000, 900, 10),  # repeated snapshot
                                          record("2026-10-20T07:03:00Z", "r2", 2000, 1900, 20)])
            rollout(day / "rollout-2026-10-20T07-05-00-sub.jsonl", "sub", "main", [record("2026-10-20T07:06:00Z", "r3", 500, 400, 5)])
            rollout(nxt / "rollout-2026-10-21T00-01-00-nested.jsonl", "nested", "sub", [record("2026-10-21T00:02:00Z", "r4", 300, 200, 3)])
            rollout(day / "rollout-2026-10-20T08-00-00-other.jsonl", "other", None, [record("2026-10-20T08:01:00Z", "r5", 99999, 0, 999)])
            meta = Path(temporary) / "m.json"
            run("init", "--output", str(meta), "--client", "codex")
            out = json.loads(run("import-codex-rollout", "--file", str(meta), "--rollout", str(main), "--label", "s").stdout)
            self.assertEqual((out["requests"], out["subagents"], out["subagent_requests"], out["method"]), (4, 2, 2, "records"))
            self.assertEqual((out["input_tokens"], out["output_tokens"]), (3800, 38), "the unrelated session is not counted")
            entry = kit.load_run_metadata(meta)["entries"][0]
            self.assertEqual(entry["breakdown"]["cached_input"], 3400)
            self.assertEqual(entry["breakdown"]["subagent_input_tokens"], 800)
            only = json.loads(run("import-codex-rollout", "--file", str(meta), "--rollout", str(main), "--label", "m", "--no-subagents").stdout)
            self.assertEqual((only["requests"], only["subagents"]), (2, 0))

    def test_tokens_are_split_by_model_and_shown_in_the_report(self):
        """Field request: the report's usage block shows input and output tokens per model, so a run that used a main
        model and a smaller sub-agent model can be read model by model. Claude Code names the model on every response;
        a Codex response belongs to the model of the turn it answers."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            lines = [{"type": "assistant", "uuid": "a1", "timestamp": "2026-10-20T07:00:05Z", "message": {"id": "m1", "model": "model-big",
                                                                                                         "usage": {"input_tokens": 100, "cache_read_input_tokens": 900, "output_tokens": 40}}},
                     {"type": "assistant", "uuid": "a2", "timestamp": "2026-10-20T07:01:05Z", "message": {"id": "m2", "model": "model-small",
                                                                                                         "usage": {"input_tokens": 10, "output_tokens": 5}}},
                     {"type": "assistant", "uuid": "a3", "timestamp": "2026-10-20T07:02:05Z", "message": {"id": "m3", "model": "model-big",
                                                                                                         "usage": {"input_tokens": 50, "output_tokens": 20}}},
                     # field case: Claude Code writes an API error as a "<synthetic>" assistant message with zero usage
                     {"type": "assistant", "uuid": "a4", "timestamp": "2026-10-20T07:03:05Z", "message": {"id": "m4", "model": "<synthetic>",
                                                                                                         "usage": {"input_tokens": 0, "output_tokens": 0}}}]
            transcript = root / "t.jsonl"
            transcript.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
            meta = root / "m.json"
            run("init", "--output", str(meta), "--client", "claude-code")
            self.assertEqual(run("import-claude-transcript", "--file", str(meta), "--transcript", str(transcript), "--label", "s").returncode, 0)
            loaded = kit.load_run_metadata(meta)
            self.assertEqual(loaded["by_model"], [("model-big", 1050, 60, 2, 900), ("model-small", 10, 5, 1, 0)])
            self.assertNotIn("<synthetic>", loaded["models_seen"], "a synthetic message is no model and no request")
            self.assertEqual(loaded["totals"]["requests"], 3)
            html = kit.usage_block_html(loaded)
            self.assertIn("Tokens by model", html)
            # field request: the input cell also says how much of it was read from the prompt cache
            self.assertRegex(html, r"<td>model-big</td><td[^>]*>1,050<div class=\"small\">900 of which cached</div></td><td[^>]*>60</td><td[^>]*>2</td>")
            self.assertRegex(html, r"<td>model-small</td><td[^>]*>10</td>", "no cache reads: no second line")
            self.assertIn("  - model-big: Input tokens 1,050 (900 of which cached) · Output tokens 60 · Requests 2", kit.usage_block_markdown(loaded))
            self.assertIn("  - model-small: Input tokens 10 · Output tokens 5 · Requests 1", kit.usage_block_markdown(loaded))
            self.assertIn("model-big: input 1,050 (900 of which cached) · output 60 · 2 requests; model-small: input 10 · output 5 · 1 requests", kit.run_metadata_html(loaded))
            ko = kit.usage_block_html(loaded, lambda text: {"Tokens by model": "\ubaa8\ub378\ubcc4 \ud1a0\ud070", "of which cached": "\uce90\uc2dc \uc0ac\uc6a9"}.get(text, text))
            self.assertIn("\ubaa8\ub378\ubcc4 \ud1a0\ud070", ko, "the heading follows the report's language")
            self.assertIn("900 \uce90\uc2dc \uc0ac\uc6a9", ko, "so does the cached line")
            # Codex: the turn_context before a response names its model
            day = root / "sessions/2026/10/20"; day.mkdir(parents=True)
            usage = lambda rid, inp, out, cached=0: {"timestamp": "2026-10-20T07:05:00Z", "type": "token_usage_record", "payload": {"response_id": rid, "usage": {"input_tokens": inp, "cached_input_tokens": cached, "output_tokens": out}}}  # noqa: E731
            rollout = day / "rollout-2026-10-20T07-00-00-main.jsonl"
            rollout.write_text("\n".join(json.dumps(x) for x in [
                {"timestamp": "2026-10-20T07:00:00Z", "type": "session_meta", "payload": {"id": "main"}},
                {"timestamp": "2026-10-20T07:00:01Z", "type": "turn_context", "payload": {"model": "model-c"}}, usage("r1", 1000, 10, 600), usage("r2", 2000, 20, 1500),
                {"timestamp": "2026-10-20T07:06:00Z", "type": "turn_context", "payload": {"model": "model-d"}}, usage("r3", 300, 3)]) + "\n")
            codex = root / "c.json"
            run("init", "--output", str(codex), "--client", "codex")
            self.assertEqual(run("import-codex-rollout", "--file", str(codex), "--rollout", str(rollout), "--label", "s").returncode, 0)
            self.assertEqual(kit.load_run_metadata(codex)["by_model"], [("model-c", 3000, 30, 2, 2100), ("model-d", 300, 3, 1, 0)])
            # an entry recorded by hand (no split) counts under its own model; a malformed split is ignored
            hand = root / "h.json"
            run("init", "--output", str(hand), "--model", "model-x")
            run("add", "--file", str(hand), "--label", "s4", "--input-tokens", "700", "--output-tokens", "70", "--requests", "7")
            data = json.loads(hand.read_text()); data["entries"][0]["breakdown"] = {"by_model": {"model-y": {"input_tokens": "lots"}}}
            hand.write_text(json.dumps(data))
            self.assertEqual(kit.load_run_metadata(hand)["by_model"], [("model-x", 700, 70, 7, 0)])
            # an older run-metadata.json whose split has no cached field still loads, with nothing cached shown
            data["entries"][0]["breakdown"] = {"by_model": {"model-y": {"input_tokens": 5, "output_tokens": 1, "requests": 1}}}
            hand.write_text(json.dumps(data))
            self.assertEqual(kit.load_run_metadata(hand)["by_model"], [("model-y", 5, 1, 1, 0)])

    def test_codex_rollout_uses_cumulative_delta(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)

            def snap(stamp, inp, cached, out, reasoning):
                return {"timestamp": stamp, "type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {
                    "input_tokens": inp, "cached_input_tokens": cached, "output_tokens": out, "reasoning_output_tokens": reasoning, "total_tokens": inp + out}}}}
            lines = [{"timestamp": "2026-10-20T06:50:00Z", "type": "session_meta", "payload": {"id": "s"}},
                     snap("2026-10-20T06:55:00Z", 1000, 900, 50, 10),
                     {"timestamp": "2026-10-20T07:01:00Z", "type": "turn_context", "payload": {"model": "model-c"}},
                     snap("2026-10-20T07:02:00Z", 64284, 61956, 430, 266), snap("2026-10-20T07:02:01Z", 64284, 61956, 430, 266),
                     snap("2026-10-20T07:05:00Z", 124314, 120960, 552, 384), snap("2026-10-20T09:00:00Z", 999999, 0, 9999, 0)]
            rollout = root / "rollout.jsonl"
            rollout.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
            meta = root / "m.json"
            run("init", "--output", str(meta), "--client", "codex")
            result = run("import-codex-rollout", "--file", str(meta), "--rollout", str(rollout), "--label", "s", "--since", "2026-10-20T07:00:00Z", "--until", "2026-10-20T08:00:00Z")
            self.assertEqual(result.returncode, 0, result.stderr)
            out = json.loads(result.stdout)
            self.assertEqual((out["requests"], out["input_tokens"], out["output_tokens"], out["models"]), (2, 123314, 502, ["model-c"]))
            entry = kit.load_run_metadata(meta)["entries"][0]
            self.assertEqual(entry["breakdown"]["cached_input"], 120060)
            self.assertEqual(entry["breakdown"]["reasoning_output"], 374)
            self.assertIsNone(entry["inference_seconds"])
            self.assertEqual(run("import-codex-rollout", "--file", str(meta), "--rollout", str(rollout), "--label", "x", "--since", "2027-01-01T00:00:00Z").returncode, 1)

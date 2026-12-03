import base64
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from test_workflow import load

locale = load("locale_artifacts", "skills/aws-mcp-setup/scripts/localize_artifacts.py")
kit = load("report_kit_locale", "skills/aws-modernization-pathway/scripts/report_kit.py")
KO = {
    "Assessment": "\ud3c9\uac00",
    "Found 2 issues": "2\uac1c \ubb38\uc81c \ud655\uc778\ud568",
    "Details": "\uc138\ubd80\uc0ac\ud56d",
    "Architecture": "\uc544\ud0a4\ud14d\ucc98",
    "Service": "\uc11c\ube44\uc2a4",
    "See": "\ucc38\uc870",
    "Pillar": "\uc601\uc5ed",
    "Score": "\uc810\uc218",
    "Security": "\ubcf4\uc548",
    "Review encryption": "\uc554\ud638\ud654 \uac80\ud1a0 \uad8c\uc7a5",
}


def bundle(root):
    root.mkdir()
    (root/"raw").mkdir()
    svg='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 100"><title>Architecture</title><g data-node-id="node1"><text x="20" y="50">Service</text></g></svg>'
    embedded=base64.b64encode(svg.encode()).decode()
    (root/"report.html").write_text(f'''<!doctype html><html lang="en"><head><title>Assessment</title>
<style>body{{font:16px Arial}}code{{color:red}}</style></head><body><h1>Assessment</h1>
<p>Found 2 issues</p><p>f0001 EBS_ENCRYPTION FAIL</p>
<a href="details.md" title="Details">Details</a><img src="diagram.png" alt="Architecture">
<img src="data:image/svg+xml;base64,{embedded}" alt="Architecture">
<pre><code>print("Keep English")</code></pre><script type="application/json">{{"raw":"Keep English"}}</script>
</body></html>''')
    (root/"details.md").write_text('''# Assessment

Found 2 issues

See [Details](report.html).

`f0001` `EBS_ENCRYPTION` `FAIL`

```bash
echo "Keep English"
```

| Pillar | Score |
|---|---:|
| Security | 81.8 |
''')
    (root/"diagram.svg").write_text(svg)
    (root/"diagram.png").write_bytes(b"stale preview")
    (root/"report-preview.png").write_bytes(b"stale report preview")
    (root/"brand.png").write_bytes(b"unchanged bitmap asset")
    (root/"raw/e0001.json").write_text('{"observation":"Keep raw evidence","value":2}')
    (root/"findings.json").write_text(json.dumps({"checks":[{
        "id":"f0001","rule_id":"EBS_ENCRYPTION","status":"FAIL","weight":2,
        "resource_id":"111111111111:us-east-1:ec2.volume:vol-0123456789abcdef0",
        "evidence_ids":["e0001"],"observation":"Found 2 issues","recommendation":"Review encryption"
    }]}))
    (root/"scorecard.json").write_text('{"Security":{"score":81.8}}')
    (root/"qa-summary.json").write_text('{"status":"pass"}')


def translated_plan(root, language="ko"):
    plan=locale.prepare(root,locale.resolve_language(request=language))
    for unit in plan["units"].values():
        if unit["source"] in KO:
            unit["target"]=KO[unit["source"]]
        else:
            # The only remaining prose unit consists entirely of stable codes.
            if unit["source"]!="f0001 EBS_ENCRYPTION FAIL":
                raise AssertionError(unit["source"])
            unit["preserve"]=True
    return plan


class LocalizationTests(unittest.TestCase):
    def test_usage_block_is_rendered_in_the_target_language_and_refreshes_do_not_invalidate_the_plan(self):
        """Field case: the stop hook rewrites the report's usage block after every turn, also while the report is being
        translated, and apply then failed with "source artifacts changed"; a second prepare to the same path failed with
        "File exists". The usage block is now left out of the units and the hash and rendered in the target language,
        a prepare onto an existing plan carries its translations over, and the localized summary names its language."""
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "run"
            source = run / "06-assessment"
            source.mkdir(parents=True)
            (run / "run-metadata.json").write_text(json.dumps({"schema_version": "1.0", "agent_client": "codex", "entries": [
                {"label": "s", "source": "codex rollout (r.jsonl)", "model_id": "model-a", "input_tokens": 100, "output_tokens": 10, "requests": 2}]}))
            usage = lambda n: f"<!--moda-usage--><p>Input tokens {n}</p><!--/moda-usage-->"  # noqa: E731
            (source / "assessment.html").write_text(f'<!doctype html><html lang="en"><body><h1>Assessment</h1>{usage(100)}<p>Found 2 issues</p></body></html>')
            (source / "assessment-summary.json").write_text(json.dumps({"language": "en", "status": "Final"}))
            decision = locale.resolve_language(request="ko")
            plan = locale.prepare(source, decision)
            self.assertNotIn("Input tokens 100", {u["source"] for u in plan["units"].values()}, "the usage block is not translated by hand")
            for unit in plan["units"].values():
                unit["target"] = KO.get(unit["source"]) or unit.get("target")
                unit["preserve"] = unit["target"] is None
            # the stop hook refreshes the English report's usage block before apply
            (source / "assessment.html").write_text(f'<!doctype html><html lang="en"><body><h1>Assessment</h1>{usage(250)}<p>Found 2 issues</p></body></html>')
            locale.apply(plan, run / "06-assessment-ko")
            html = (run / "06-assessment-ko/assessment.html").read_text()
            self.assertIn("\ud3c9\uac00", html)
            self.assertNotIn("Input tokens 250", html)
            self.assertIn("<!--moda-usage-->", html, "the block is there for the stop hook to refresh")
            self.assertIn("\uc785\ub825 \ud1a0\ud070", html, "rendered in Korean from run-metadata.json")
            summary = json.loads((run / "06-assessment-ko/assessment-summary.json").read_text())
            self.assertEqual((summary["language"], summary["source_language"]), ("ko", "en"))
            # a second prepare to the same path replaces the plan and keeps its translations
            work = Path(tmp) / "work"
            work.mkdir()
            out = work / "ko.plan.json"
            (work / "ctx.json").write_text(json.dumps(decision))
            import subprocess, sys  # noqa: E401
            cmd = [sys.executable, str(Path(locale.__file__)), "prepare", "--source", str(source), "--context", str(work / "ctx.json"), "--output", str(out)]
            self.assertEqual(subprocess.run(cmd, capture_output=True, text=True).returncode, 0)
            first = json.loads(out.read_text())
            for unit in first["units"].values():
                unit["target"] = KO.get(unit["source"]) or unit.get("target")
            out.write_text(json.dumps(first))
            again = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
            second = json.loads(out.read_text())
            self.assertEqual({u["source"]: u["target"] for u in second["units"].values()}, {u["source"]: u["target"] for u in first["units"].values()})

    def test_separator_count_applies_to_fact_lines_not_sentences(self):
        """Field case (2.3.4-pr3): the new separator check asked to keep every " · " while the glossary asks for commas
        in sentences; 48 units had to be rewritten around the conflict. The count now applies to labels and fact lines."""
        plan = {"output_language": "ko", "glossary": locale.load_glossary("ko"), "units": {}}
        fact = {"source": "Interface · policy: full access", "target": "\uc778\ud130\ud398\uc774\uc2a4, \uc815\ucc45: \uc804\uccb4 \uc561\uc138\uc2a4"}
        self.assertIn("separators", locale.unit_error(plan, fact, "ko") or "")
        sentence = {"source": "Enable rotation · logging and backups for the secrets.", "target": "\uc2dc\ud06c\ub9bf\uc758 \uad50\uccb4, \ub85c\uae45, \ubc31\uc5c5 \ud65c\uc131\ud654 \ud544\uc694."}
        self.assertNotIn("separators", locale.unit_error(plan, sentence, "ko") or "")

    def test_summary_run_metadata_refresh_does_not_invalidate_a_plan_and_finalize_marks_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "run"
            source = run / "06-assessment"
            source.mkdir(parents=True)
            (source / "assessment.html").write_text('<!doctype html><html lang="en"><body><h1>Assessment</h1></body></html>')
            (source / "assessment-summary.json").write_text(json.dumps({"language": "en", "run_metadata": {"requests": 1}}))
            plan = locale.prepare(source, locale.resolve_language(request="ko"))
            for unit in plan["units"].values():
                unit["target"] = KO.get(unit["source"]) or unit.get("target")
                unit["preserve"] = unit["target"] is None
            (source / "assessment-summary.json").write_text(json.dumps({"language": "en", "run_metadata": {"requests": 9}}))
            locale.apply(plan, run / "06-assessment-ko")
            qa = Path(tmp) / "layout-check.json"
            qa.write_text(json.dumps({"status": "issues"}))
            self.assertEqual(locale.finalize(run / "06-assessment-ko", qa)["status"], "requires_visual_qa")
            qa.write_text(json.dumps({"status": "pass"}))
            result = locale.finalize(run / "06-assessment-ko", qa)
            self.assertEqual(result["status"], "complete")
            record = json.loads((run / "06-assessment-ko/localization.json").read_text())
            self.assertEqual((record["visual_qa"], record["language_review"]), ("pass", "pass"))

    def test_language_precedence_and_standalone_fallback(self):
        self.assertEqual(locale.resolve_language("ja","ko",{"output_language":"de"})["output_language"],"ja")
        self.assertEqual(locale.resolve_language(request="KO-kr")["output_language"],"ko-kr")
        self.assertEqual(locale.resolve_language(inherited={"output_language":"fr"})["language_source"],"inherited")
        self.assertEqual(locale.resolve_language()["language_source"],"standalone_cli_fallback")
        for bad in ("../ko","ko;execute","auto!","<html>"):
            with self.subTest(bad=bad),self.assertRaises(ValueError):locale.language_tag(bad)

    def test_missing_translation_fails_before_output_creation(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/"source";bundle(root);out=Path(d)/"ko"
            plan=locale.prepare(root,locale.resolve_language(request="ko"))
            with self.assertRaisesRegex(ValueError,"every prose unit"):locale.apply(plan,out)
            self.assertFalse(out.exists())

    def test_localized_assessment_has_one_fixed_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "06-assessment"; src.mkdir()
            (src / "assessment.md").write_text("# Title\n\nA sentence to translate.\n")
            plan = locale.prepare(src, {"output_language": "ko", "language_source": "explicit"})
            for unit in plan["units"].values():
                unit["target"] = "번역"
            with self.assertRaises(ValueError):
                locale.apply(plan, Path(tmp) / "06-assessment.ko")
            result = locale.apply(plan, Path(tmp) / "06-assessment-ko")
            self.assertTrue((Path(tmp) / "06-assessment-ko/assessment.md").is_file(), result)

    def test_localizes_prose_embedded_svg_and_json_without_changing_evidence(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/"source";bundle(root);out=Path(d)/"ko"
            original={str(p.relative_to(root)):p.read_bytes() for p in root.rglob("*") if p.is_file()}
            result=locale.apply(translated_plan(root),out)
            page=(out/"report.html").read_text()
            self.assertIn('lang="ko"',page)
            self.assertIn(KO["Found 2 issues"],page)
            self.assertIn('href="details.md"',page)
            self.assertIn('print("Keep English")',page)
            self.assertIn('{"raw":"Keep English"}',page)
            encoded=page.split("data:image/svg+xml;base64,",1)[1].split('"',1)[0]
            embedded=base64.b64decode(encoded).decode()
            self.assertIn(KO["Service"],embedded)
            self.assertEqual(kit.scan_svg((out/"diagram.svg").read_text())[0][1]["viewbox"],"0 0 400 100")
            self.assertIn('data-node-id="node1"',embedded)
            md=(out/"details.md").read_text()
            self.assertIn(f'[{KO["Details"]}](report.html)',md)
            self.assertIn('echo "Keep English"',md)
            self.assertIn('`EBS_ENCRYPTION`',md)
            before=json.loads((root/"findings.json").read_text())
            after=json.loads((out/"findings.json").read_text())
            for key in ("id","rule_id","status","weight","resource_id","evidence_ids"):
                self.assertEqual(before["checks"][0][key],after["checks"][0][key])
            self.assertEqual(after["checks"][0]["observation"],KO["Found 2 issues"])
            for name in ("raw/e0001.json","scorecard.json","brand.png"):
                self.assertEqual((out/name).read_bytes(),original[name])
            self.assertEqual({str(p.relative_to(root)):p.read_bytes() for p in root.rglob("*") if p.is_file()},original)
            self.assertFalse((out/"diagram.png").exists())
            self.assertEqual(set(result["rasters_to_regenerate"]),{"diagram.png","report-preview.png"})
            self.assertEqual(json.loads((out/"qa-summary.json").read_text())["status"],"requires_localization_qa")
            self.assertEqual(result["status"],"requires_visual_qa")

    def test_number_words_may_become_digits_and_sentence_punctuation_is_not_part_of_a_path(self):
        """Field case (2.3.5-pr3): translators wrote "three" as "3\uac1c" and the checker refused 50 units (added {'3': 1});
        a path at a sentence end took the period with it ('shopnow/order-api:latest.') and its translation was refused."""
        self.assertTrue(locale.protected_match("three subnets in two zones", "\uc601\uc5ed 2\uacf3\uc758 \uc11c\ube0c\ub137 3\uac1c"))
        self.assertTrue(locale.protected_match("the second listener", "2\ubc88\uc9f8 \ub9ac\uc2a4\ub108"))
        self.assertTrue(locale.protected_match("three subnets", "\uc138 \uac1c\uc758 \uc11c\ube0c\ub137"), "the word may also stay a word")
        self.assertFalse(locale.protected_match("three subnets", "\uc11c\ube0c\ub137 4\uac1c"), "a number the source does not have")
        self.assertFalse(locale.protected_match("three subnets", "\uc11c\ube0c\ub137 3\uac1c, 3\uac1c"), "only as many digits as words")
        self.assertFalse(locale.protected_match("three subnets in 2 zones", "\uc11c\ube0c\ub137 3\uac1c"), "a source number is still kept")
        self.assertTrue(locale.protected_match("The service runs shopnow/order-api:latest.",
                                               "\uc11c\ube44\uc2a4\ub294 shopnow/order-api:latest\ub97c \uc2e4\ud589\ud569\ub2c8\ub2e4."))
        self.assertTrue(locale.protected_match("See https://docs.aws.amazon.com/a.html.", "https://docs.aws.amazon.com/a.html \ucc38\uc870"))
        self.assertFalse(locale.protected_match("Runs shopnow/order-api:latest.", "shopnow/order-api:v2 \uc2e4\ud589"))

    def test_brief_keeps_fact_line_separators_and_allows_number_words(self):
        """The brief said not to join nouns with " · " in a long target while the checker counted the separators of fact
        lines; translators dropped them (147 refusals in one run). The brief now states both rules as the checker applies them."""
        brief = locale.BRIEF
        self.assertIn("keeps every ` \u00b7 ` and the fields in the same order", brief)
        self.assertIn("In a sentence longer than 40 characters", brief)
        self.assertIn('"three subnets" may be written with 3', brief)
        plan = {"output_language": "ko", "glossary": locale.load_glossary("ko"), "units": {}}
        long_fact = {"source": "Engine Redis 7.1 \u00b7 cache.t3.micro \u00b7 us-east-1a \u00b7 encryption in transit off",
                     "target": "\uc5d4\uc9c4 Redis 7.1 \u00b7 cache.t3.micro \u00b7 us-east-1a \u00b7 \uc804\uc1a1 \uc911 \uc554\ud638\ud654 \uaebc\uc9d0"}
        self.assertIsNone(locale.unit_error(plan, long_fact, "ko"), "a long fact line keeps its separators without a glossary refusal")

    def test_a_separator_the_english_sentence_uses_may_stay(self):
        """Field case (2.3.6-pr3): 31 to 38 units per Korean run were refused for keeping a " \u00b7 " the English sentence
        itself has ("f0068 \u00b7 ..."); only a separator the translation adds is refused."""
        plan = {"output_language": "ko", "glossary": locale.load_glossary("ko"), "units": {}}
        source = "Related findings f0068 \u00b7 f0071 show that the cluster has one writer and no reader in another zone."
        kept = {"source": source, "target": "\uad00\ub828 \uc810\uac80 f0068 \u00b7 f0071\uc5d0 \ub530\ub974\uba74 \ud074\ub7ec\uc2a4\ud130\uc5d0 \ub77c\uc774\ud130 \ud558\ub098\ub9cc \uc788\uace0 \ub2e4\ub978 \uc601\uc5ed\uc5d0 \ub9ac\ub354\uac00 \uc5c6\uc2b5\ub2c8\ub2e4."}
        self.assertNotIn("avoid", locale.unit_error(plan, kept, "ko") or "")
        added = {"source": "The cluster has one writer and no reader in another zone, so a zone outage stops orders.",
                 "target": "\ud074\ub7ec\uc2a4\ud130 \u00b7 \ub77c\uc774\ud130 \ud558\ub098 \u00b7 \ub2e4\ub978 \uc601\uc5ed\uc5d0 \ub9ac\ub354 \uc5c6\uc74c, \uc601\uc5ed \uc7a5\uc560 \uc2dc \uc8fc\ubb38\uc774 \uba48\ucda5\ub2c8\ub2e4."}
        self.assertIn("avoid", locale.unit_error(plan, added, "ko") or "")

    def test_plus_counts_colon_labels_and_a_second_apply(self):
        """Field cases (2.3.7-pr3): "+6 more" written as "6\uac74 \ub354" was refused; "Findings:" was not pre-filled like
        "Findings" and came back untranslated; a second apply after a fix needed the earlier output deleted by hand."""
        self.assertTrue(locale.protected_match("+6 more", "6\uac74 \ub354"))
        self.assertFalse(locale.protected_match("+6 more", "7\uac74 \ub354"))
        self.assertFalse(locale.protected_match("Value -1", "\uac12 1"), "a minus sign still counts")
        with tempfile.TemporaryDirectory() as d:
            labels = Path(d) / "labels/06-assessment"
            labels.mkdir(parents=True)
            (labels / "a.md").write_text("# Report\n\nFindings:\n\nFindings\n", encoding="utf-8")
            units = {u["source"]: u for u in locale.prepare(labels, locale.resolve_language(request="ko"))["units"].values()}
            self.assertEqual(units["Findings:"]["target"], units["Findings"]["target"] + ":")
            self.assertTrue(units["Findings:"].get("from_glossary"))
            run = Path(d) / "run"
            run.mkdir()
            root = run / "06-assessment"
            bundle(root)
            plan = translated_plan(root)
            out = run / "06-assessment-ko"
            locale.apply(plan, out)
            (out / "marker.txt").write_text("first apply")
            locale.apply(plan, out)
            self.assertFalse((out / "marker.txt").exists(), "the second apply writes a fresh folder")
            self.assertEqual(len(list((run / "localization-work").glob("replaced-*/06-assessment-ko/marker.txt"))), 1, "the first one is kept aside")
            other = run / "elsewhere"
            other.mkdir()
            with self.assertRaisesRegex(ValueError, "fresh output"):
                locale.apply(plan, other)

    def test_both_may_become_two(self):
        """Field case (2.3.8-pr3): "both zones" written as "2\uac1c \uc601\uc5ed" was refused (added {'2': 1})."""
        self.assertTrue(locale.protected_match("both zones", "2\uac1c \uc601\uc5ed \ubaa8\ub450"))
        self.assertFalse(locale.protected_match("both zones", "3\uac1c \uc601\uc5ed"))

    def test_units_of_the_same_form_are_translated_alike(self):
        """Field case (2.3.12-pr3): the Korean diagram showed "AZ us-east-1a" next to "\uac00\uc6a9 \uc601\uc5ed us-east-1b"
        and "NAT gateway" next to "NAT \uac8c\uc774\ud2b8\uc6e8\uc774": the translator returned some labels unchanged and
        merge kept them as preserved. A unit of a translated form now takes that translation; one that cannot is refused."""
        def unit(source, target=None, preserve=False):
            return {"source": source, "target": target, "preserve": preserve, "files": ["assessment.html"]}
        plan = {"output_language": "ko", "glossary": locale.load_glossary("ko"), "units": {
            "a": unit("NAT gateway shopnow-nat-a", "NAT \uac8c\uc774\ud2b8\uc6e8\uc774 shopnow-nat-a"),
            "b": unit("NAT gateway shopnow-nat-b", None, True),
            "c": unit("AZ us-east-1b", "\uac00\uc6a9 \uc601\uc5ed us-east-1b"),
            "d": unit("AZ us-east-1a", None, True),
            "e": unit("public \u00b7 zonal \u00b7 nat-0a1b2c3d4e5f60718", "\ud37c\ube14\ub9ad \u00b7 \uc601\uc5ed\ud615 \u00b7 nat-0a1b2c3d4e5f60718"),
            "f": unit("public \u00b7 zonal \u00b7 nat-0f0e0d0c0b0a09080", None, True),
            "g": unit("shopnow-catalog-api (shopnow-orders)", None, True),
            "h": unit("shopnow-orders-api (shopnow-catalog)", None, True)}}
        self.assertEqual(len(locale.check(plan)), 3, "the English siblings are listed")
        self.assertTrue(any("same form" in item["error"] for item in locale.check(plan)))
        self.assertEqual(locale.fill_same_form(plan), 3)
        self.assertEqual(plan["units"]["b"]["target"], "NAT \uac8c\uc774\ud2b8\uc6e8\uc774 shopnow-nat-b")
        self.assertEqual(plan["units"]["d"]["target"], "\uac00\uc6a9 \uc601\uc5ed us-east-1a")
        self.assertEqual(plan["units"]["f"]["target"], "\ud37c\ube14\ub9ad \u00b7 \uc601\uc5ed\ud615 \u00b7 nat-0f0e0d0c0b0a09080")
        self.assertTrue(plan["units"]["g"]["preserve"], "names only: nothing to translate, nothing filled")
        self.assertEqual(locale.check(plan), [])
        # A diagram type label left in English with no translated sibling is refused through the glossary.
        alone = {"output_language": "ko", "glossary": locale.load_glossary("ko"), "units": {"x": unit("Internet gateway shopnow-igw", None, True)}}
        self.assertIn("Internet gateway", locale.check(alone)[0]["error"])
        kept = {"output_language": "ko", "glossary": locale.load_glossary("ko"), "units": {
            "x": unit("ECS service order-api runs two tasks.", "ECS service order-api\uc5d0\uc11c \ud0dc\uc2a4\ud06c 2\uac1c \uc2e4\ud589.")}}
        self.assertIn("ECS service", locale.check(kept)[0]["error"])

    def test_changed_protected_tokens_or_new_urls_are_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/"source";bundle(root)
            for target in ("Found 3 issues","Found 2 issues https://example.invalid"):
                plan=translated_plan(root)
                plan["units"][locale.unit_id("Found 2 issues")]["target"]=target
                with self.subTest(target=target),self.assertRaisesRegex(ValueError,"protected"):
                    locale.apply(plan,Path(d)/"out")
            source="Account 111111111111 in us-east-1 has f0001 EBS_ENCRYPTION FAIL"
            for target in (source.replace("us-east-1","us-west-2"),source.replace("f0001","f0002")):
                self.assertNotEqual(locale.PROTECTED.findall(source),locale.PROTECTED.findall(target))
            self.assertNotEqual(locale.PROTECTED.findall("Rate 50%"),locale.PROTECTED.findall("Rate 50"))
            self.assertNotEqual(locale.PROTECTED.findall("Value -1"),locale.PROTECTED.findall("Value 1"))
            # Status values are protected as values; the same words inside a sentence are ordinary words.
            self.assertFalse(locale.protected_match("conditional", "조건부 권장"))
            self.assertTrue(locale.protected_match("0 of 1 topic(s) with a confirmed subscriber", "확인된 구독자가 있는 토픽 0개(전체 1개)"))
            self.assertFalse(locale.protected_match("status FAIL", "상태 미충족"))
            # A month written as a word may become a number; any other new number is still refused.
            self.assertTrue(locale.protected_match("generally available Mar 2026", "2026년 3월 정식 출시"))
            self.assertFalse(locale.protected_match("generally available in 2026", "2026년 3월 정식 출시"))
            # A time-zone offset or a sign is not a "+" separator between nouns.
            self.assertEqual(locale.glossary_violations("2026-11-23T07:33:26+00:00까지 쓰기가 없었습니다.", {"+": "x"}, allow_bullets=False), [])
            self.assertEqual(locale.glossary_violations("경보 + 대시보드를 추가합니다.", {"+": "x"}, allow_bullets=False), ["+"])

    def test_source_changes_and_skill_roots_are_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/"source";bundle(root)
            plan=translated_plan(root)
            (root/"raw/e0001.json").write_text("{}")
            with self.assertRaisesRegex(ValueError,"source artifacts changed"):locale.apply(plan,Path(d)/"ko")
            (root/"SKILL.md").write_text("# English definition")
            with self.assertRaisesRegex(ValueError,"not skill definitions"):locale.prepare(root,locale.resolve_language())

    def test_english_copy_and_fresh_locale_source_requirement(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/"source";bundle(root)
            plan=locale.prepare(root,locale.resolve_language("en-US"))
            out=Path(d)/"en"
            locale.apply(plan,out)
            self.assertIn('lang="en-us"',(out/"report.html").read_text())
            with self.assertRaisesRegex(ValueError,"canonical bundle"):locale.prepare(out,locale.resolve_language(request="ko"))
            with self.assertRaisesRegex(ValueError,"fresh output"):locale.apply(plan,root/"nested")

    def test_entities_markup_and_self_closing_svg_stay_valid(self):
        text='<HTML LANG="en"><body><p>A &amp; B</p></body></HTML>'
        translated=locale.convert_text(text,".html",lambda s:'<script>alert</script>' if s=="A & B" else None,"ko")
        self.assertIn('&lt;script&gt;',translated)
        self.assertNotIn('<script>',translated)
        self.assertNotIn('LANG="en"',translated)
        svg=locale.convert_text('<svg xmlns="http://www.w3.org/2000/svg"/>',".svg",lambda s:None,"ja")
        self.assertEqual(kit.scan_svg(svg)[0][1]["lang"],"ja")


    def test_glossary_prefills_terms_and_rejects_avoided_phrases(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)/"src"; root.mkdir()
            (root/"report.md").write_text("# Key issues\n\nThe app uses the MySQL dialect.\n")
            decision={"output_language":"ko","language_source":"request"}
            plan=locale.prepare(root,decision)
            self.assertEqual(plan["glossary"]["path"],"glossary.ko.json")
            key_unit=next(u for u in plan["units"].values() if u["source"]=="Key issues")
            self.assertEqual(key_unit["target"],"핵심 문제")
            self.assertTrue(key_unit.get("from_glossary"))
            sentence=next(u for u in plan["units"].values() if u["source"].startswith("The app uses"))
            sentence["target"]="앱이 MySQL 방언 사용."
            with self.assertRaises(ValueError):
                locale.apply(plan,Path(temporary)/"out-bad")
            sentence["target"]="앱이 MySQL 호환 SQL 사용."
            locale.apply(plan,Path(temporary)/"out")
            self.assertIn("핵심 문제",(Path(temporary)/"out"/"report.md").read_text())

    def test_preserved_target_language_text_follows_the_glossary_and_list_numbers_are_not_prose(self):
        """Text the agents wrote in Korean (key issues, Specialist SA Agent advice) is preserved, so the glossary's replaced
        terms are checked on it too; a renderer list line "**1. Title** (a · b)" keeps its separators; a rendering that keeps
        the English name ("Pod Identity(...)") is accepted."""
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)/"src"; root.mkdir()
            (root/"report.md").write_text("# Key issues\n\n경보 대신 알람이라고 쓴 문장입니다.\n\nPod Identity\n")
            plan=locale.prepare(root,{"output_language":"ko","language_source":"request"})
            korean=next(u for u in plan["units"].values() if u["source"].startswith("경보 대신"))
            korean["preserve"]=True
            pod=next(u for u in plan["units"].values() if u["source"]=="Pod Identity")
            self.assertEqual(pod["target"],"Pod Identity(파드에 IAM 역할을 주는 EKS 기능)")
            with self.assertRaises(ValueError):
                locale.apply(plan,Path(temporary)/"out-bad")
            korean["preserve"]=False; korean["target"]="경보라고 고쳐 쓴 문장."
            locale.apply(plan,Path(temporary)/"out")
            self.assertIn("Pod Identity(파드에",(Path(temporary)/"out"/"report.md").read_text())
        self.assertEqual(locale.glossary_violations("**1. 경보가 사람에게 닿게 하고 기본 경보를 갖추기** (며칠 작업 · 비용 증가)",{" · ":"x"},False),[])
        terms={"Suggestion":"제언","Alternatives":"대안"}
        self.assertEqual(locale.untranslated_label("**Suggestion** 먼저 구독을 추가합니다.",terms,"ko"),"Suggestion")
        self.assertEqual(locale.untranslated_label("Alternatives: 예약 조정을 쓰는 방안.",terms,"ko"),"Alternatives")
        self.assertIsNone(locale.untranslated_label("Amazon ECS 서비스는 그대로 둡니다.",terms,"ko"))
        self.assertEqual(locale.glossary_violations("첫 문장입니다. 둘째 문장 · 나열",{" · ":"x"},False),[" · "])


if __name__=="__main__":
    unittest.main()

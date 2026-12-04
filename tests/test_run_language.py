"""One language per run: canonical artifacts are English, a non-English report is translated once at the end."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import run_python  # noqa: E402
from test_specialists import load, build_run, good_advice, write_review  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
kit = load("kit_for_language", "skills/aws-modernization-pathway/scripts/report_kit.py")
advice = load("advice_for_language", "skills/aws-modernization-pathway/scripts/advice.py")
report = load("report_for_language", "skills/aws-modernization-pathway/scripts/assessment_report.py")
review = load("review_for_language", "skills/aws-architecture-review/scripts/review.py")
diagram = load("diagram_for_language", "skills/aws-architecture-review/scripts/diagram.py")
locale = load("locale_for_language", "skills/aws-mcp-setup/scripts/localize_artifacts.py")
moda = load("moda_for_language", "skills/moda-skill/scripts/moda.py")
KO = "\ub9ac\ub354\ub97c \ucd94\uac00\ud558\ub294 \uac83\uc744 \uad8c\ud569\ub2c8\ub2e4"  # a Korean sentence


class RunLanguageTests(unittest.TestCase):
    def test_non_english_prose_is_told_apart_from_a_foreign_name(self):
        self.assertTrue(kit.non_english_prose(KO))
        self.assertTrue(kit.non_english_prose(f"Aurora {KO}"))
        self.assertFalse(kit.non_english_prose("Add a reader to cluster \uc8fc\ubb38-db in us-east-1a."), "a resource name in another script is allowed")
        self.assertFalse(kit.non_english_prose("Add a reader in us-east-1a."))

    def test_every_agent_written_input_refuses_another_language(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = build_run(Path(tmp))
            adv = good_advice()
            adv["summary"] = KO + ". " + KO + "."
            write_review(run, "database", adv)
            self.assertIn("not in English", " ".join(advice.validate(advice.Context(run), "database")["errors"]))
            issues = Path(tmp) / "key-issues.json"
            issues.write_text(json.dumps({"issues": [{"title": KO, "problem": "p", "impact": "i", "urgency": "now", "finding_ids": ["f0001"],
                                                      "action": "Adding a reader would keep the service up. A smaller class is the alternative."}]}))
            with self.assertRaisesRegex(ValueError, "not in English"):
                report.load_key_issues(issues, {"f0001"})
        self.assertTrue(review.manual_language_errors([{"id": "m0001", "observation": KO}]))
        self.assertEqual(review.manual_language_errors([{"id": "m0001", "observation": "One writer and no reader."}]), [])
        graph = {"groups": [], "nodes": [{"id": "n1", "label": KO}], "edges": []}
        with self.assertRaisesRegex(ValueError, "not in English"):
            diagram.validate_graph(graph)

    def test_status_names_the_deliverable_of_the_run_language(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "artifacts/w/20260101T000000Z"
            for rel in ("01-setup/access-check.json", "02-toolkit/toolkit-check.json", "03-as-is/inventory.json", "03-as-is-enriched/inventory.json", "04-review/findings.json",
                        "04-review/diagrams/as-is.aws.svg", "05-modernization/pathways.json", "06-assessment/assessment.html"):
                (run / rel).parent.mkdir(parents=True, exist_ok=True); (run / rel).write_text("{}")
            (run / "scope.json").write_text(json.dumps({"output_language": "ko"}))
            info = moda.inspect(run)
            self.assertEqual((info["language"], info["deliverable"]), ("ko", None))
            self.assertIn("not translated yet", moda.table(info))
            (run / "06-assessment-ko").mkdir(); (run / "06-assessment-ko/assessment.html").write_text("<html></html>")
            info = moda.inspect(run)
            self.assertEqual(info["deliverable"], "06-assessment-ko/assessment.html")
            (run / "scope.json").write_text(json.dumps({"output_language": "en"}))
            self.assertEqual(moda.inspect(run)["deliverable"], "06-assessment/assessment.html")

    def test_scope_defaults_to_english(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "scope.json"
            r = run_python(str(ROOT / "skills/aws-cli-setup/scripts/scope.py"), "write", "--account", "111111111111", "--regions", "us-east-1",
                           "--workload-name", "w", "--type", "account", "--profile", "p", "--confirmed-by", "defaults", "--output", str(out), capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(out.read_text())["output_language"], "en")

    def test_chunks_merge_and_check_list_every_problem(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "06-assessment"; root.mkdir()
            (root / "assessment.md").write_text("# Key issues\n\nThe cluster has 1 writer and no reader.\n\nFound 2 issues in f0001.\n\nshopnow-db-1\n")
            plan = locale.prepare(root, {"output_language": "ko", "language_source": "explicit"})
            folder = Path(tmp) / "chunks"
            result = locale.chunks(plan, folder)
            self.assertEqual(result["units"], 2, "the glossary label is pre-filled and the identifier-only unit is kept")
            self.assertTrue((folder / "BRIEF.md").is_file()); self.assertTrue((folder / "chunk-00.glossary.json").is_file())
            self.assertIn("chunk-check --file chunk-NN.ko.txt", (folder / "BRIEF.md").read_text())
            lines = (folder / "chunk-00.src.txt").read_text().splitlines()
            ids = json.loads((folder / "chunk-00.ids.json").read_text())
            self.assertEqual([line.split("| ", 1)[0] for line in lines], ["1", "2"])
            self.assertEqual([plan["units"][k]["source"] for k in ids], [line.split("| ", 1)[1] for line in lines])
            targets = ["\ud074\ub7ec\uc2a4\ud130\uc5d0 \ub77c\uc774\ud130 1\uac1c, \ub9ac\ub354 \uc5c6\uc74c." if "writer" in line else "f0001\uc5d0\uc11c 3\uac1c \ubb38\uc81c" for line in lines]
            out = folder / "chunk-00.ko.txt"
            # A translator's own check lists the changed number by its line before the report checker sees it.
            out.write_text("".join(f"{n}| {t}\n" for n, t in enumerate(targets, 1)))
            problems, units = locale.chunk_check(out)
            self.assertEqual(units, 2)
            self.assertEqual(len(problems), 1, problems)
            self.assertRegex(problems[0], r"^\d: translation changed protected identifiers")
            merged = locale.merge(plan, folder)
            self.assertEqual((merged["merged"], merged["missing"]), (2, []))
            problems = locale.check(plan)
            self.assertEqual(len(problems), 1, problems)
            self.assertIn("missing {'2': 1}, added {'3': 1}", problems[0]["error"])
            key = problems[0]["unit"]
            plan["units"][key]["target"] = "f0001\uc5d0\uc11c 2\uac1c \ubb38\uc81c"
            self.assertEqual(locale.check(plan), [])
            # Korean sentences end in the noun form: a polite or plain verb ending is refused, the noun form passes.
            writer = next(k for k, u in plan["units"].items() if "writer" in u["source"])
            for ending in ("\ud074\ub7ec\uc2a4\ud130\uc5d0 \ub77c\uc774\ud130 1\uac1c\uac00 \uc788\uace0 \ub9ac\ub354\ub294 \uc5c6\uc2b5\ub2c8\ub2e4.", "\ud074\ub7ec\uc2a4\ud130\uc5d0 \ub77c\uc774\ud130 1\uac1c\uac00 \uc788\uace0 \ub9ac\ub354\ub294 \uc5c6\ub2e4."):
                plan["units"][writer]["target"] = ending
                self.assertIn("style rules", locale.check(plan)[0]["error"])
            plan["units"][writer]["target"] = "\ud074\ub7ec\uc2a4\ud130\uc5d0 \ub77c\uc774\ud130 1\uac1c, \ub9ac\ub354 \uc5c6\uc74c."
            self.assertEqual(locale.check(plan), [])
            out = locale.apply(plan, Path(tmp) / "06-assessment-ko")
            self.assertEqual(out["output_language"], "ko")
            again = locale.prepare(root, {"output_language": "ko", "language_source": "explicit"})
            self.assertEqual(locale.reuse(again, plan), 3, "a re-render reuses earlier translations and preserved units")
            # Only the numbers changed (an elapsed time after a re-render): the earlier translation with the new numbers.
            shifted = {"output_language": "ko", "units": {"a": {"source": "Run wall-clock: 24 h 3 min from the start", "target": None, "preserve": False}}}
            earlier = {"output_language": "ko", "units": {"b": {"source": "Run wall-clock: 23 h 39 min from the start", "target": "\uc2e4\ud589 \uc2dc\uac04 23\uc2dc\uac04 39\ubd84", "preserve": False}}}
            self.assertEqual(locale.reuse(shifted, earlier), 1)
            self.assertEqual(shifted["units"]["a"]["target"], "\uc2e4\ud589 \uc2dc\uac04 24\uc2dc\uac04 3\ubd84")

    def test_chunk_files_numbered_lines_subset_glossary_and_invalid_numbering(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "06-assessment"; root.mkdir()
            (root / "assessment.md").write_text("# Key issues\n\nThe cluster has 1 writer and no reader.\n\nThe NAT gateway serves two subnets.\n\nOne alarm has no subscriber.\n")
            plan = locale.prepare(root, {"output_language": "ko", "language_source": "explicit"})
            plan_path = Path(tmp) / "ko.plan.json"; plan_path.write_text(json.dumps(plan, ensure_ascii=False))
            folder = Path(tmp) / "chunks"
            r = run_python(str(ROOT / "skills/aws-mcp-setup/scripts/localize_artifacts.py"), "chunks", "--plan", str(plan_path), "--folder", str(folder), capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            terms = json.loads((folder / "chunk-00.glossary.json").read_text())["terms"]
            full = json.loads((folder / "chunks.json").read_text())["glossary"]["terms"]
            self.assertLess(len(terms), len(full), "each translator reads only the terms its chunk uses")
            self.assertTrue(all(t.lower() in (folder / "chunk-00.src.txt").read_text().lower() for t in terms))
            count = len((folder / "chunk-00.src.txt").read_text().splitlines())
            # A file that drops one number and repeats another: merge leaves the chunk out, names the numbers, exits 3.
            out = folder / "chunk-00.ko.txt"
            out.write_text("1| \ud074\ub7ec\uc2a4\ud130\uc5d0 \ub77c\uc774\ud130 1\uac1c, \ub9ac\ub354 \uc5c6\uc74c.\n1| \uc911\ubcf5\n")
            r = run_python(str(ROOT / "skills/aws-mcp-setup/scripts/localize_artifacts.py"), "merge", "--plan", str(plan_path), "--folder", str(folder), capture_output=True, text=True)
            self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
            invalid = json.loads(r.stdout)["invalid"]["chunk-00.ko.txt"]
            self.assertIn("number 1 appears twice", invalid)
            self.assertTrue(any(p.startswith("numbers missing: 2") for p in invalid), invalid)
            r = run_python(str(ROOT / "skills/aws-mcp-setup/scripts/localize_artifacts.py"), "chunk-check", "--file", str(out), capture_output=True, text=True)
            self.assertEqual(r.returncode, 3)
            self.assertIn("numbers missing", r.stdout)
            # Splitting again moves the earlier files aside, so an old translation never pairs with new numbers.
            r = run_python(str(ROOT / "skills/aws-mcp-setup/scripts/localize_artifacts.py"), "chunks", "--plan", str(plan_path), "--folder", str(folder), capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse((folder / "chunk-00.ko.txt").exists())
            self.assertTrue(list(folder.glob("replaced-*/chunk-00.ko.txt")))
            self.assertEqual(len((folder / "chunk-00.src.txt").read_text().splitlines()), count)

    def test_a_zone_label_left_in_english_is_refused(self):
        """Field case: a Codex translator returned both 'AZ us-east-1a' and 'AZ us-east-1b' unchanged, so no unit of the
        form was translated and the Korean diagram kept six English zone labels."""
        glossary = json.loads((ROOT / "skills/aws-mcp-setup/assets/glossary.ko.json").read_text(encoding="utf-8"))
        plan = {"output_language": "ko", "glossary": {"terms": glossary["terms"], "avoid": glossary.get("avoid", {}),
                                                      "target_patterns": glossary.get("target_patterns", [])}}
        self.assertIn("report label 'AZ' must be translated", locale.unit_error(plan, {"source": "AZ us-east-1a", "preserve": True, "target": None}, "ko") or "")
        self.assertIsNone(locale.unit_error(plan, {"source": "AZ us-east-1a", "preserve": False, "target": "\uac00\uc6a9 \uc601\uc5ed us-east-1a"}, "ko"))
        self.assertIsNone(locale.unit_error(plan, {"source": "shopnow-db-1", "preserve": True, "target": None}, "ko"))

    def test_merge_still_reads_json_chunks_of_an_earlier_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "06-assessment"; root.mkdir()
            (root / "assessment.md").write_text("# Key issues\n\nThe cluster has 1 writer and no reader.\n")
            plan = locale.prepare(root, {"output_language": "ko", "language_source": "explicit"})
            key = next(k for k, u in plan["units"].items() if "writer" in u["source"])
            folder = Path(tmp) / "chunks"; folder.mkdir()
            (folder / "chunk-00.src.json").write_text(json.dumps({key: plan["units"][key]["source"]}))
            (folder / "chunk-00.ko.json").write_text(json.dumps({key: "\ud074\ub7ec\uc2a4\ud130\uc5d0 \ub77c\uc774\ud130 1\uac1c, \ub9ac\ub354 \uc5c6\uc74c."}, ensure_ascii=False))
            self.assertEqual(locale.merge(plan, folder)["merged"], 1)

    def test_word_by_word_substitution_and_translated_identifiers_are_refused(self):
        bad = "Other \uc6cc\ud06c\ub85c\ub4dcs\uc5d0\uc11c the \uacc4\uc815 were \ud3c9\uac00 \uc804."
        self.assertIn("glued", locale.english_prose(bad))
        mixed = "Consider enabling image scan coverage \ubc0f immutable release tags after confirming the current build for each repository."
        self.assertIn("function words", locale.english_prose(mixed).replace("English left in the sentence", "function words"))
        good = "us-east-1a\uc5d0 Aurora \ub9ac\ub354 \ucd94\uac00 \uad8c\uc7a5. `aws eks list-insights` \uacb0\uacfc \ud655\uc778 \ud544\uc694."
        self.assertIsNone(locale.english_prose(good))
        source = "ECR scan on push: repository/cdk-hnb659fds-container-assets-111122223333-us-east-1"
        self.assertFalse(locale.protected_match(source, "ECR \ud478\uc2dc \uc2a4\uce94: \ub9ac\ud3ec\uc9c0\ud1a0\ub9ac/cdk-hnb659fds-container-assets-111122223333-us-east-1"),
                         "a resource path keeps its prefix")
        self.assertTrue(locale.protected_match(source, "ECR \ud478\uc2dc \uc2a4\uce94: repository/cdk-hnb659fds-container-assets-111122223333-us-east-1"))
        self.assertTrue(locale.protected_match("read/write and/or", "\uc77d\uae30/\uc4f0\uae30 \ub610\ub294"), "plain word pairs are not identifiers")

    def test_a_translated_report_redraws_its_diagrams_from_translated_labels(self):
        aws = load("aws_diagram_for_language", "skills/aws-architecture-review/scripts/aws_diagram.py")
        graph = {"title": "Data tier", "groups": [{"id": "vpc", "label": "VPC shop", "kind": "vpc", "parent": None, "resource_ids": []}],
                 "nodes": [{"id": "n1", "label": "Aurora writer orders", "detail": "the only instance", "service": "rds", "type": "rds.instance", "group": "vpc", "state": "retained", "resource_ids": []},
                           {"id": "n2", "label": "Aurora reader", "detail": "in another zone", "service": "rds", "type": "rds.instance", "group": "vpc", "state": "proposed", "resource_ids": []}],
                 "edges": [{"id": "e1", "source": "n1", "target": "n2", "label": "replication", "state": "proposed"}]}
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "d"
            aws.render(graph, out, "diagram", "Data tier", "Arrows are configured paths.", None)
            inputs = json.loads((out / "diagram.render.json").read_text())
            self.assertEqual(inputs["graph"]["nodes"][1]["label"], "Aurora reader")
            import base64
            svg = (out / "diagram.aws.svg").read_text().strip()
            page = Path(tmp) / "06-assessment"; page.mkdir()
            (page / "assessment.html").write_text(f'<!doctype html><html lang="en"><body><p>Proposed reader.</p><figure data-render="{base64.b64encode((out / "diagram.render.json").read_bytes()).decode()}"><a>{svg}</a></figure></body></html>')
            plan = locale.prepare(page, {"output_language": "ko", "language_source": "explicit"})
            sources = {u["source"] for u in plan["units"].values()}
            self.assertIn("Aurora reader", sources); self.assertIn("in another zone", sources); self.assertIn("Legend", sources)
            self.assertNotIn("in another", sources, "labels are units whole, not as wrapped line fragments")
            terms = sorted(((t, r) for t, r in plan["glossary"]["terms"].items() if " " in t), key=lambda tr: -len(tr[0]))
            for u in plan["units"].values():
                if not u.get("target"):
                    text = u["source"]
                    for term, rendering in terms:
                        text = text.replace(term, rendering)
                    # a stand-in translation: the English function words go, so the checker sees a translated sentence
                    text = " ".join(locale.ENGLISH_FUNCTION_WORDS.sub(" ", text).split())
                    u["target"] = "\ubc88\uc5ed " + text if locale.NEEDS_WORDS.search(u["source"]) else None
                    u["preserve"] = u["target"] is None
            locale.apply(plan, Path(tmp) / "06-assessment-ko")
            html = (Path(tmp) / "06-assessment-ko/assessment.html").read_text()
            self.assertIn("\ubc88\uc5ed Aurora reader", html, "the redrawn drawing carries the translated label")
            self.assertIn('data-renderer="aws_diagram"', html)
            self.assertNotIn(">Aurora reader<", html)


    def test_a_drawing_with_views_is_redrawn_with_its_chips_in_the_report_language(self):
        """The report shows a drawing with several views one at a time behind chips; the chips, the zoom link title and
        every view are redrawn in the report's language as one block, so no translated text is edited twice."""
        import base64
        renderer = load("aws_diagram_for_views", "skills/aws-architecture-review/scripts/aws_diagram.py")
        kit = load("report_kit_for_views", "skills/aws-architecture-review/scripts/report_kit.py")
        graph = {"title": "Network", "groups": [{"id": "vpc", "label": "VPC shop", "kind": "vpc", "parent": None, "resource_ids": []}],
                 "nodes": [{"id": "n1", "label": "Aurora writer orders", "service": "rds", "type": "rds.instance", "group": "vpc", "state": "observed", "resource_ids": []}],
                 "edges": [],
                 "overview": {"groups": [], "edges": [{"id": "ov-e1", "source": "ov-a", "target": "ov-b", "label": "peering", "state": "observed_configuration"}],
                              "nodes": [{"id": "ov-a", "label": "VPC shop", "type": "ec2.vpc", "service": "vpc", "state": "observed", "resource_ids": []},
                                        {"id": "ov-b", "label": "VPC data", "type": "ec2.vpc", "service": "vpc", "state": "observed", "resource_ids": []}]}}
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "d"
            renderer.render(graph, out, "diagram", "Network", None, None)
            svg = (out / "diagram.aws.svg").read_text().strip()
            block = kit.diagram_views(svg, "zoom-as-is", lambda part: f'<a class="zoom-open" href="#zoom-as-is" title="Click to enlarge">{part}</a>')
            self.assertIn("Network overview", block)
            page = Path(tmp) / "06-assessment"; page.mkdir()
            data = base64.b64encode((out / "diagram.render.json").read_bytes()).decode()
            (page / "assessment.html").write_text(f'<!doctype html><html lang="en"><body><p>Proposed reader.</p><figure class="zoomable" id="zoom-as-is" data-render="{data}">{block}'
                                                  f'<a class="zoom-close" href="#top">Close</a></figure><p>After the drawing.</p></body></html>')
            plan = locale.prepare(page, {"output_language": "ko", "language_source": "explicit"})
            sources = {u["source"] for u in plan["units"].values()}
            self.assertIn("Network overview", sources); self.assertIn("Click to enlarge", sources); self.assertIn("After the drawing.", sources)
            terms = sorted(((t, r) for t, r in plan["glossary"]["terms"].items() if " " in t), key=lambda tr: -len(tr[0]))
            for u in plan["units"].values():
                if not u.get("target"):
                    text = u["source"]
                    for term, rendering in terms:
                        text = text.replace(term, rendering)
                    u["target"] = "\ubc88\uc5ed " + " ".join(locale.ENGLISH_FUNCTION_WORDS.sub(" ", text).split()) if locale.NEEDS_WORDS.search(u["source"]) else None
                    u["preserve"] = u["target"] is None
            locale.apply(plan, Path(tmp) / "06-assessment-ko")
            html = (Path(tmp) / "06-assessment-ko/assessment.html").read_text()
            self.assertEqual(html.count('<div class="dg-views"'), 1); self.assertEqual(html.count("<!--/dg-views-->"), 1)
            self.assertIn("<b>1</b>\ub124\ud2b8\uc6cc\ud06c \uac1c\uc694</label>", html, "the chips are in the report's language (the glossary's term)")
            self.assertIn("<b>2</b>\ubc88\uc5ed Architecture</label>", html)
            self.assertEqual(html.count('class="zoom-open"'), 2); self.assertNotIn('title="Click to enlarge"', html, "the zoom link title is translated too")
            self.assertRegex(html, r"<!--/dg-views--><a class=\"zoom-close\" href=\"#top\">[^<]+</a></figure><p>\ubc88\uc5ed [^<]+</p></body>",
                             "the markup after the block is intact and its text translated once")
            self.assertEqual(html.count('data-view="1"'), 1); self.assertEqual(html.count('data-view="2"'), 1)


if __name__ == "__main__":
    unittest.main()

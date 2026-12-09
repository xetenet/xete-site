#!/usr/bin/env python3
"""Each gate must reject a bad input. Run: python3 scripts/test_generate_xete_page.py"""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import generate_xete_page as g  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def draft(topic, extra=""):
    words = " ".join("%s%d" % (topic, i) for i in range(400))
    return ('<p class="answer">Short answer about %s.</p><section><h2>Body</h2><p>%s</p>%s</section>'
            '<section><h2>Install xete-mcp</h2><div class="codeblock">$ uvx xete-mcp</div></section>'
            % (topic, words, extra))


class Gates(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="xete-guides-test-"))
        self.addCleanup(shutil.rmtree, self.root)
        (self.root / "pages").mkdir()
        (self.root / "scripts" / "guides").mkdir(parents=True)
        shutil.copy(ROOT / "pages" / "docs.html", self.root / "pages")
        for name in ("sitemap.xml", "llms.txt", "routes.txt"):
            shutil.copy(ROOT / name, self.root)
        shutil.copy(ROOT / "scripts" / "xete_facts.json", self.root / "scripts")
        self.queue = [self.entry("alpha", "published"), self.entry("bravo", "queued")]
        self.drafts = {"alpha": draft("alpha"), "bravo": draft("bravo")}

    def entry(self, slug, status):
        return {"slug": slug, "title": "Title " + slug, "category": "Cat", "status": status,
                "scenario_brief": " ".join(slug + str(i) for i in range(12)),
                "target_query": "query " + slug, "published_on": "2026-01-01"}

    def site(self):
        (self.root / "scripts" / "xete_topics_queue.json").write_text(json.dumps(self.queue))
        for slug, text in self.drafts.items():
            (self.root / "scripts" / "guides" / (slug + ".html")).write_text(text)
        return g.Site(self.root)

    def rejects(self, expected, extra="", text=None):
        self.drafts["alpha"] = text if text is not None else draft("alpha", extra)
        site = self.site()
        before = (self.root / "sitemap.xml").read_bytes()
        with self.assertRaises(g.GateError) as caught:
            site.build()
        self.assertIn(expected, str(caught.exception))
        self.assertFalse((self.root / "pages" / "guides").exists())
        self.assertEqual(before, (self.root / "sitemap.xml").read_bytes())

    def test_clean_draft_builds_and_hides_queued(self):
        self.site().build()
        self.assertTrue((self.root / "pages" / "guides" / "alpha.html").exists())
        self.assertFalse((self.root / "pages" / "guides" / "bravo.html").exists())
        for name in ("sitemap.xml", "llms.txt", "routes.txt", "pages/guides.html"):
            text = (self.root / name).read_text()
            self.assertIn("/guides/alpha", text, name)
            self.assertNotIn("bravo", text, name)

    def test_build_twice_is_identical(self):
        first = self.site().build()
        self.assertEqual(first, self.site().build())

    def test_gate1_unknown_tool(self):
        self.rejects("unknown tool name", "<p>Call xete_send_money now.</p>")

    def test_gate1_unknown_env(self):
        self.rejects("unknown env var", "<p>Set XETE_MAGIC.</p>")

    def test_gate1_wrong_program_id(self):
        self.rejects("unknown on-chain address", "<p>GPCsJ6kvrQ61wDG8bpP8315ge7AHfmsUHdxTD7LQ6CoK</p>")

    def test_gate1_invented_parameter(self):
        self.rejects("has no parameter", "<p>xete_settle_claim(escrow_id=a, salt=b, force=True)</p>")

    def test_gate1_missing_parameter(self):
        self.rejects("missing required", "<p>xete_settle_claim(escrow_id=a)</p>")

    def test_gate1_invented_command(self):
        self.rejects("not on the allow-list", '<div class="codeblock">$ ./verify-settlement.sh</div>')

    def test_gate1_bad_config(self):
        self.rejects("MCP config", '<div class="codeblock">{"mcpServers":{"x":{"command":"npx"}}}</div>')

    def test_gate1_unknown_path(self):
        self.rejects("unknown xete.net path", "<p>https://xete.net/send</p>")

    def test_gate2_duplicate_scenario(self):
        self.queue[1]["scenario_brief"] = self.queue[0]["scenario_brief"]
        self.rejects("scenario briefs nearly identical")

    def test_gate3_overlap(self):
        self.drafts["bravo"] = draft("alpha")
        self.rejects("prose overlap")

    def test_gate4_filler(self):
        self.rejects("filler phrase", "<p>Let us delve into it.</p>")

    def test_gate4_unqualified_claim(self):
        self.rejects("unqualified claim", "<p>The identity is unbannable.</p>")

    def test_shape_escrow(self):
        self.rejects("our own term", "<p>Funds wait in escrow.</p>")

    def test_shape_coined_term(self):
        self.rejects("our own term", "<p>Send the claim ticket.</p>")

    def test_shape_xete_in_answer(self):
        self.rejects("general terms", text=draft("alpha").replace("Short answer", "Use xete-mcp: answer"))

    def test_shape_xete_before_general_answer(self):
        self.rejects("before introducing xete", text=draft("alpha").replace("<p>alpha0", "<p>xete alpha0"))

    def test_shape_names_xete_allows_it(self):
        self.queue[0]["names_xete"] = True
        self.drafts["alpha"] = draft("alpha").replace("Short answer", "Use xete-mcp: answer")
        self.site().build()

    def test_shape_name_wording_held(self):
        self.rejects("name wording is on hold", "<p>Pay the seller by its on-chain name.</p>")

    def test_shape_names_topic_allows_it(self):
        self.queue[0]["names_topic"] = True
        self.drafts["alpha"] = draft("alpha") + "<p>Pay the seller by its on-chain name.</p>"
        self.site().build()

    def test_shape_missing_install(self):
        self.rejects("Install xete-mcp", text=draft("alpha").replace("Install xete-mcp", "Setup"))

    def test_gate4_pricing_messaging(self):
        self.rejects("banned", "<p>We offer free messaging.</p>")

    def test_gate4_missing_wallet_caveat(self):
        self.rejects("low-balance", "<p>Set XETE_SOL_KEYPAIR.</p>")

    def test_gate4_claims_section(self):
        self.rejects("missing or undone", "<h2>What we won't claim</h2>")

    def test_gate4_untested_wording(self):
        self.rejects("missing or undone", "<p>Hosted runners have not been tried.</p>")

    def test_gate5_link_to_unpublished_guide_is_plain_text(self):
        self.drafts["alpha"] = draft("alpha", '<p>See <a href="/guides/bravo">the bravo guide</a>.</p>')
        page = self.site().outputs()["pages/guides/alpha.html"]
        self.assertIn("See the bravo guide.", page)
        self.assertNotIn('href="/guides/bravo"', page)

    def test_gate5_published_while_on_hold(self):
        self.queue[0]["hold"] = "waiting"
        self.rejects("published while on hold")

    def test_gate5_drip_publishes_next_and_skips_held(self):
        self.queue.insert(1, dict(self.entry("charlie", "queued"), hold="waiting"))
        self.drafts["charlie"] = draft("charlie")
        chosen, skipped = self.site().drip(1, "2026-02-02")
        self.assertEqual(["bravo"], chosen)
        self.assertEqual("charlie", skipped[0][0])
        self.assertIn("/guides/bravo", (self.root / "sitemap.xml").read_text())


if __name__ == "__main__":
    unittest.main()

"""The read-only web agent: it reads pages and answers, and it cannot do more."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "scripts"))
import web_task  # noqa: E402


class FakeModel:
    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    def generate(self, prompt, timeout=None):
        self.prompts.append(prompt)
        return self.replies.pop(0)


class HtmlTests(unittest.TestCase):
    def test_markup_and_scripts_are_gone(self):
        raw = ("<html><head><style>b{}</style></head><body><h1>عنوان</h1>"
               "<script>var x = 1;</script><p>نص &amp; كلام</p></body></html>")
        text = web_task.html_to_text(raw)
        self.assertIn("عنوان", text)
        self.assertIn("نص & كلام", text)
        self.assertNotIn("var x", text)
        self.assertNotIn("<", text)


class StepTests(unittest.TestCase):
    def test_a_fetch_step_is_read(self):
        self.assertEqual(web_task.parse_step('{"action":"fetch","url":"https://a.example/x"}'),
                         ("fetch", "https://a.example/x"))

    def test_a_fenced_answer_is_read(self):
        step = web_task.parse_step('```json\n{"action":"answer","text":"تمام"}\n```')
        self.assertEqual(step, ("answer", "تمام"))

    def test_garbage_is_not_a_step(self):
        self.assertIsNone(web_task.parse_step("مش JSON"))
        self.assertIsNone(web_task.parse_step('{"action":"buy","url":"x"}'))


class UrlTests(unittest.TestCase):
    def test_only_public_http_pages(self):
        self.assertEqual(web_task.safe_url("https://example.com/a"), "https://example.com/a")
        for bad in ("file:///etc/passwd", "http://localhost:8080/", "ftp://x/y", "javascript:1"):
            self.assertIsNone(web_task.safe_url(bad), bad)


class RunTests(unittest.TestCase):
    def test_it_fetches_then_answers(self):
        model = FakeModel(['{"action":"fetch","url":"https://example.com"}',
                           '{"action":"answer","text":"الإجابة"}'])
        pages = {"https://example.com": ("نص الصفحة", None)}
        answer, err = web_task.run("السؤال", model,
                                   fetch=lambda u: pages.get(u, (None, "HTTP 404")))
        self.assertIsNone(err)
        self.assertEqual(answer, "الإجابة")
        self.assertIn("نص الصفحة", model.prompts[1])

    def test_a_page_that_fails_is_reported_to_the_model_and_the_loop_goes_on(self):
        model = FakeModel(['{"action":"fetch","url":"https://example.com/gone"}',
                           '{"action":"answer","text":"مقدرتش أوصل"}'])
        answer, err = web_task.run("السؤال", model, fetch=lambda u: (None, "HTTP 404"))
        self.assertIsNone(err)
        self.assertEqual(answer, "مقدرتش أوصل")
        self.assertIn("HTTP 404", model.prompts[1])

    def test_an_unusable_plan_returns_the_models_own_words(self):
        model = FakeModel(["مش عارف أبدأ"])
        answer, err = web_task.run("السؤال", model, fetch=lambda u: (None, "HTTP 404"))
        self.assertEqual(answer, "مش عارف أبدأ")

    def test_a_model_that_cannot_be_reached_is_an_error_not_an_answer(self):
        from orchestrator.modelclient import ModelAPIError

        class Down:
            def generate(self, prompt, timeout=None):
                raise ModelAPIError("all models failed", kind="quota")

        answer, err = web_task.run("السؤال", Down())
        self.assertIsNone(answer)
        self.assertIn("quota", err)

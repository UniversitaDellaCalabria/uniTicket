from django.conf import settings
from django.core import mail
from django.test import SimpleTestCase, TestCase

from uni_ticket import utils
from uni_ticket.emails import render_email_html
from uni_ticket.settings import NEW_TICKET_CREATED, NEW_TICKET_CREATED_EMPLOYEE_BODY

from .test_16_models import ORMFixtureMixin


URL = "https://ticket.test/ticket/abc/"


class Test_RenderEmailHtml(SimpleTestCase):

    def test_title_without_hostname(self):
        html = render_email_html(f"{settings.HOSTNAME} - richiesta creata", "b")
        self.assertIn("<title>Richiesta creata</title>", html)

    def test_escapes_user_data(self):
        html = render_email_html(
            "<b>s</b>",
            'Oggetto: <script>x</script>\n- <img src=x> (https://a.test/)\n<i>y</i>',
        )
        for tag in ("<script>", "<img", "<i>", "<b>"):
            self.assertNotIn(tag, html)

    def test_action_sentence_becomes_button(self):
        html = render_email_html(
            "s", f"Text\n\nClicca qui {URL} per aprire.", action_url=URL
        )
        self.assertIn(">Clicca qui per aprire</a>", html)
        self.assertEqual(html.count(f'href="{URL}"'), 2)

    def test_action_default_label(self):
        for line in (f"URL: {URL}", f"<{URL}>", "no url"):
            html = render_email_html("s", line, action_url=URL, action_label="Go")
            self.assertIn(">Go</a>", html)

    def test_long_action_sentence_is_kept(self):
        html = render_email_html("s", f"{'word ' * 20}{URL}", action_url=URL)
        self.assertIn("word word", html)
        self.assertIn(">Apri la richiesta</a>", html)

    def test_no_action(self):
        self.assertNotIn("<a ", render_email_html("s", "body"))

    def test_separators_dropped_and_list_links(self):
        html = render_email_html(
            "s", " - Subject (x) (http://a.test/1)\n", header="Hi\n\n----------\n"
        )
        self.assertNotIn("-----", html)
        self.assertIn(">Subject (x)</a>", html)


class Test_HtmlMails(ORMFixtureMixin, TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.build_fixture()

    def _html(self):
        self.assertEqual(len(mail.outbox), 1)
        content, mimetype = mail.outbox[0].alternatives[0]
        self.assertEqual(mimetype, "text/html")
        return content

    def test_send_custom_mail(self):
        utils.send_custom_mail(
            "s", [self.user], NEW_TICKET_CREATED,
            params={"hostname": "h", "added_text": "Added {x}",
                    "ticket": "code", "url": URL},
            force=True,
        )
        self.assertIn(f"Clicca qui {URL} per", mail.outbox[0].body)
        html = self._html()
        self.assertIn("Added {x}", html)
        self.assertIn(f'href="{URL}"', html)

    def test_send_ticket_mail_to_operators(self):
        utils.send_ticket_mail_to_operators(
            None, self.ticket, self.category, NEW_TICKET_CREATED_EMPLOYEE_BODY,
            {"hostname": "h", "ticket_url": URL, "ticket_user": self.user,
             "ticket_subject": "<b>subject</b>", "ticket_description": "d",
             "destination_office": self.office},
        )
        self.assertIn("&lt;b&gt;subject&lt;/b&gt;", self._html())

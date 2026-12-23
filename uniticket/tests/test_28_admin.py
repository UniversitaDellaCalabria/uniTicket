from django.contrib import admin
from django.contrib.auth import get_user_model
from django.db.models import ForeignKey
from django.forms.models import _get_foreign_key
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse


class AdminSearchTest(TestCase):
    """
    Checks that the search fields of every registered admin are valid
    """

    def test_search_fields(self):
        request = RequestFactory().get("/", {"q": "test"})
        request.user = get_user_model().objects.create_superuser(
            username="admin", password="x", email="admin@test.it"
        )
        for model, model_admin in admin.site._registry.items():
            if not model_admin.search_fields:
                continue
            with self.subTest(model=model.__name__):
                queryset, _ = model_admin.get_search_results(
                    request, model.objects.all(), "test"
                )
                # the query is built (and fails) only when evaluated
                list(queryset)


class AdminRawIdFieldsTest(SimpleTestCase):
    """
    Checks that every editable foreign key uses the raw id widget
    """

    def _check(self, model_admin, model, parent_fk=None):
        for field in model._meta.fields:
            if (
                not isinstance(field, ForeignKey)
                or not field.editable
                or field == parent_fk
                or field.name in model_admin.readonly_fields
            ):
                continue
            with self.subTest(admin=type(model_admin).__name__, field=field.name):
                self.assertIn(field.name, model_admin.raw_id_fields)
                self.assertNotIn(field.name, model_admin.autocomplete_fields)
        for inline_class in getattr(model_admin, "inlines", []):
            inline = inline_class(model, admin.site)
            self._check(
                inline,
                inline.model,
                _get_foreign_key(model, inline.model, fk_name=inline.fk_name),
            )

    def test_foreign_keys_are_raw(self):
        for model, model_admin in admin.site._registry.items():
            self._check(model_admin, model)


class AdminRawIdPagesTest(TestCase):
    """
    Checks that the pages with raw id fields are rendered
    """

    def test_add_pages(self):
        self.client.force_login(get_user_model().objects.create_superuser(
            username="admin", password="x", email="admin@test.it"
        ))
        for url, fields in (
            ("organizational_area_organizationalstructure",
             ("id_structure_type",)),
            ("organizational_area_organizationalstructureoffice",
             ("id_organizational_structure",)),
            ("uni_ticket_ticket", ("id_created_by",)),
        ):
            with self.subTest(url=url):
                response = self.client.get(reverse(f"admin:{url}_add"))
                self.assertEqual(response.status_code, 200)
                for field in fields:
                    self.assertContains(response, f'id="lookup_{field}"')

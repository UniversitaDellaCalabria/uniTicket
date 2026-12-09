import logging
import json
import os
import sys
import uuid

from django.contrib.auth import get_user_model
from django.conf import settings
from django.contrib.admin.models import (ACTION_FLAG_CHOICES,
                                         ADDITION,
                                         CHANGE,
                                         DELETION)
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.templatetags.static import static
from django.core.validators import RegexValidator
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from django_form_builder.forms import BaseDynamicForm
from django_form_builder.models import DynamicFieldMap, SavedFormContent
from django_form_builder.utils import get_as_dict, set_as_dict

from organizational_area.models import (
    OrganizationalStructure,
    OrganizationalStructureOffice,
    OrganizationalStructureOfficeEmployee,
)
from organizational_area.settings import STRUCTURES_FOLDER

from .dynamic_form import DynamicForm
from .settings import (
    CATEGORY_CONDITIONS_ATTACHMENT_SUBFOLDER,
    CLOSING_LEVELS,
    MAX_DAILY_TICKET_PER_USER,
    NEW_TICKET_CREATED_ALERT,
    ORGANIZATION_EMPLOYEE_LABEL,
    ORGANIZATION_USER_LABEL,
    PRECOMPILED_TICKET_EXPIRE_DAYS,
    PRIORITY_LEVELS,
    SHOW_HEADING_TEXT,
    TICKET_ATTACHMENT_FOLDER,
    TICKET_CATEGORIES_FOLDER,
    TICKET_DESCRIPTION_ID,
    TICKET_MESSAGES_ATTACHMENT_SUBFOLDER,
    TICKET_MIN_DIGITS_TO_COMPRESS,
    TICKET_SUBJECT_ID,
    TICKET_TASK_ATTACHMENT_SUBFOLDER,
    TICKET_UPDATED
)
from .utils import *
from .validators import *


logger = logging.getLogger("__name__")


# _protocollo_titolario_list = settings.TITOLARIO_DICT
# _protocollo_uo_list = settings.UO_DICT
# if 'makemigrations' in sys.argv or 'migrate' in sys.argv:
#     _protocollo_titolario_list = [('', '-')]
#     _protocollo_uo_list = [('', '-')]


def _attachment_upload(instance, filename):
    """
    this function has to return the location to upload the file
    """
    folder = instance.get_folder()
    return os.path.join("{}/{}".format(folder, filename))


class Log(models.Model):
    """
    Log entry of an action on an object (ticket, task...).

    Like django.contrib.admin.models.LogEntry, but with object_id as
    PositiveIntegerField, an index on (content_type, object_id) and the
    is_public flag (public entries are visible to the ticket owner).
    """
    action_time = models.DateTimeField(
        _("action time"), default=timezone.now, editable=False
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, verbose_name=_("user")
    )
    content_type = models.ForeignKey(
        ContentType,
        on_delete=models.SET_NULL,
        verbose_name=_("content type"),
        blank=True,
        null=True,
    )
    object_id = models.PositiveIntegerField(_("object id"), blank=True, null=True)
    content_object = GenericForeignKey("content_type", "object_id")
    object_repr = models.CharField(_("object repr"), max_length=200)
    action_flag = models.PositiveSmallIntegerField(
        _("action flag"), choices=ACTION_FLAG_CHOICES
    )
    change_message = models.TextField(_("change message"), blank=True)
    is_public = models.BooleanField(default=True)

    class Meta:
        verbose_name = _("log entry")
        verbose_name_plural = _("log entries")
        ordering = ["-action_time"]
        indexes = [
            models.Index(fields=["content_type", "object_id"]),
        ]

    def __str__(self):
        return f"{self.action_time}: {self.change_message}"


class ExpirableModel(models.Model):
    """Abstract model with an optional activity window (date_start/date_end)."""
    date_start = models.DateTimeField(_("Attiva dal"), null=True, blank=True)
    date_end = models.DateTimeField(_("Attiva fino al"), null=True, blank=True)

    class Meta:
        abstract = True

    def is_expired(self):
        """Returns True if date_end is set and has already been reached."""
        if not self.date_end:
            return False
        return timezone.localtime() >= self.date_end

    def is_started(self):
        """Returns True if date_start is not set or has already been reached."""
        if not self.date_start:
            return True
        return timezone.localtime() >= self.date_start

    def is_in_progress(self):
        """Returns True if the object is started and not expired."""
        return self.is_started() and not self.is_expired()

    def is_published(self):
        """Returns True if the object is active and within its activity window."""
        return self.is_active and self.is_in_progress()

    def disable_if_expired(self):
        """Sets is_active to False and saves it if the object is active but expired."""
        if self.is_active and self.is_expired():
            self.is_active = False
            self.save(update_fields=["is_active"])


class TimeStampedModel(models.Model):
    """Abstract model with automatic creation and modification timestamps."""
    created = models.DateTimeField(auto_now_add=True)
    modified = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class OrganizationalStructureAllowedUsersList(TimeStampedModel):
    """Named list of users of a structure, enabled to open tickets in the categories that use it."""
    organizational_structure = models.ForeignKey(OrganizationalStructure,
                                                 on_delete=models.CASCADE)
    name = models.CharField(max_length=255)
    description = models.TextField(default='', blank=True)
    allowed_users = models.ManyToManyField(get_user_model(), blank=True)

    class Meta:
        ordering = ["name", "created"]
        verbose_name = _("Lista di utenti abilitati")
        
    def __str__(self):
        return "{} - {}".format(self.name, self.organizational_structure)
        
    
class TicketCategory(ExpirableModel, TimeStampedModel):
    """
    Categoria di appartenenza dei Ticket
    Definisce un particolare ambito
    """

    name = models.CharField(
        max_length=255,
        validators=[
            RegexValidator(
                regex="^(?=.*[a-zA-Z])",
                message=_("Il nome deve contenere almeno un carattere alfabetico"),
                code="invalid_name",
            ),
        ],
    )
    slug = models.SlugField(max_length=255, blank=False, null=False)
    description = models.TextField(max_length=500, null=True, blank=True)
    organizational_structure = models.ForeignKey(
        OrganizationalStructure, on_delete=models.PROTECT
    )
    organizational_office = models.ForeignKey(
        OrganizationalStructureOffice, on_delete=models.SET_NULL, null=True, blank=True
    )
    is_active = models.BooleanField(
        default=False,
        help_text=_(
            "Se disabilitato, non sarà visibile in Aggiungi Richiesta"),
    )
    not_available_message = models.CharField(
        _("Messaggio se non attiva"),
        max_length=255,
        null=True,
        blank=True,
        help_text=_(
            "Viene mostrato agli utenti " "se cercano di accedere al form"),
    )
    show_heading_text = models.BooleanField(
        _(
            "Mostra agli utenti un testo "
            "di accettazione in fase di "
            "apertura nuova richiesta"
        ),
        default=SHOW_HEADING_TEXT,
    )
    # fields to map roles
    allow_anonymous = models.BooleanField(
        _("Accessibile a Utenti anonimi"), default=False
    )
    allow_guest = models.BooleanField(_("Accessibile a Ospiti"), default=True)
    allow_user = models.BooleanField(
        _("Accessibile a Utenti dell'organizzazione"), default=True
    )
    allow_employee = models.BooleanField(
        _("Accessibile a Dipendenti dell'organizzazione"), default=True
    )
    allow_spid_cie = models.BooleanField(
        _("Accessibile solo con autenticazione SPID o CIE"), default=False
    )
    # allowed users
    allowed_users = models.ManyToManyField(get_user_model(), blank=True)
    allowed_users_lists = models.ManyToManyField(OrganizationalStructureAllowedUsersList,
                                                 blank=True)
    
    # ticket type = notification
    is_notification = models.BooleanField(
        _("Richiesta di tipo Notifica"),
        default=False,
        help_text=_(
            "Richiesta che viene " "automaticamente presa " "in carico"),
    )
    confirm_message_text = models.TextField(
        _("Messaggio di conferma"),
        max_length=500,
        blank=True,
        null=True,
        help_text=_(
            "Es: 'Hai correttamente "
            "confermato la tua partecipazione'. "
            "Apri e chiudi le parentesi graffe "
            "per inserire l'oggetto della richiesta. "
            'Lascia vuoto per usare il testo predefinito "{}"'
            ""
        ).format(NEW_TICKET_CREATED_ALERT),
    )
    footer_text = models.TextField(
        _("Testo in calce per versione stampabile"), blank=True, null=True
    )
    # fields to map roles
    receive_email = models.BooleanField(
        _("Mail ad operatori"),
        default=False,
        help_text=_("Invia email a operatori per ogni richiesta aperta"),
    )

    # hide new ticket URL from selection dropdown
    is_hidden = models.BooleanField(
        _("Accessibile solo tramite URL"), default=False)

    # protocol action required
    protocol_required = models.BooleanField(
        _("Protocollo obbligatorio"), default=False)

    # user can open multiple ticket of this category
    user_multiple_open_tickets = models.BooleanField(
        _("Gli utenti possono aprire più richieste contemporaneamente"), default=True
    )

    # maximum number of requests per user
    max_requests_per_user = models.IntegerField(
        _("Numero massimo di richieste per utente"),
        default=0,
        help_text=_("0 = illimitate")
    )

    class Meta:
        unique_together = ("slug", "organizational_structure")
        ordering = ["name"]
        verbose_name = _("Categoria della Richiesta")
        verbose_name_plural = _("Categorie delle Richieste")

    def can_be_deleted(self):
        """
        Returns True if the category can be deleted.
        """
        moduli = TicketCategoryModule.objects.filter(ticket_category=self)
        for modulo in moduli:
            if not modulo.can_be_deleted():
                return False
        return True

    def something_stops_activation(self):
        """
        Checks whether the category can be activated.

        Returns:
            A translated HTML message explaining what prevents the activation
            (missing or inactive office, no active input module, expired
            category), or False if nothing stops it.
        """
        category_module = TicketCategoryModule.objects.filter(
            ticket_category=self, is_active=True
        )
        if not self.organizational_office:
            return _(
                "Per attivare la tipologia di richiesta <b>{}</b> è necessario"
                " assegnare un ufficio di competenza"
            ).format(self)
        elif not self.organizational_office.is_active:
            return _(
                "Per attivare la tipologia di richiesta <b>{}</b> è necessario"
                " attivare l'ufficio <b>{}</b>"
            ).format(self, self.organizational_office)
        elif not category_module:
            return _(
                "Per attivare la tipologia di richiesta <b>{}</b> è necessario"
                " attivare un modulo di input"
            ).format(self)
        # elif not self.is_started():
        # return _("Per attivare la tipologia di richiesta <b>{}</b> è necessario"
        # " rimuovere o attendere la data di inizio").format(self)
        elif self.is_expired():
            return _(
                "Per attivare la tipologia di richiesta <b>{}</b> è necessario"
                " rimuovere o prolungare la data di scadenza"
            ).format(self)
        return False

    def get_folder(self):
        """
        Returns ticket attachments folder path
        """
        folder = "{}/{}/{}/{}".format(
            STRUCTURES_FOLDER,
            self.organizational_structure.slug,
            TICKET_CATEGORIES_FOLDER,
            self.slug,
        )
        return folder

    def get_conditions(self, is_printable=False):
        """
        Returns the active conditions (clauses) of the category.

        Args:
            is_printable: If True, returns only the conditions visible in
                the printable version.
        """
        conditions = TicketCategoryCondition.objects.filter(
            category=self, is_active=True
        ).select_related(
            'category',
            'category__organizational_structure'
        )
        if is_printable:
            conditions = conditions.filter(is_printable=True)
        return conditions

    def get_tasks(self, is_active=True):
        """
        Returns the predefined tasks of the category.

        Args:
            is_active: If True, returns only the active tasks.
        """
        tasks = TicketCategoryTask.objects.filter(category=self)
        if is_active:
            tasks = tasks.filter(is_active=True)
        return tasks

    def allowed_to_user(self, user):
        """
        Checks whether the user type is allowed to open tickets of the category.

        Anonymous and guest-enabled categories allow any user; otherwise
        employees and organization users are checked against allow_employee
        and allow_user.

        Returns:
            A tuple whose first item is True if the user is allowed; when
            denied for an existing user, the second item is the error message.
        """
        if not user:
            return (False,)
        if self.allow_anonymous:
            return (True,)
        if self.allow_guest:
            return (True,)
        is_employee = user_is_employee(user)
        if is_employee and self.allow_employee:
            return (True,)
        if user_is_in_organization(user) and self.allow_user:
            return (True,)
        return (False, _("Permesso negato a questa tipologia di utente"))

    def get_users_allowed_to_open_tickets(self):
        """Returns the active users enabled directly or through an allowed users list."""
        return get_user_model().objects.filter(
            Q(pk__in=self.allowed_users.values_list('pk', flat=True)) | 
            Q(organizationalstructurealloweduserslist__ticketcategory=self),
            is_active=True
        ).distinct()

    def user_can_open_tickets(self, user):
        """Returns True if the category has no allowed users restriction or the user is among the allowed ones."""
        allowed_users = self.get_users_allowed_to_open_tickets()
        if not allowed_users: return True
        return user in allowed_users
        
    def __str__(self):
        return "{}".format(self.name)


class TicketCategoryModule(models.Model):
    """
    Modulo di input per i ticket di una categoria
    """
    
    name = models.CharField(max_length=255)
    ticket_category = models.ForeignKey(
        TicketCategory, on_delete=models.CASCADE)
    created = models.DateTimeField(auto_now_add=True)
    is_active = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created"]
        verbose_name = _("Modulo di Inserimento Richiesta")
        verbose_name_plural = _("Moduli di Inserimento Richieste")

    def can_be_deleted(self):
        """Returns True if no ticket has been created with this input module."""
        # if self.is_active: return False
        ticket_collegati = Ticket.objects.filter(input_module=self).first()
        if ticket_collegati:
            return False
        return True

    def disable_other_modules(self):
        """Deactivates all the other input modules of the same category."""
        others = TicketCategoryModule.objects.filter(
            ticket_category=self.ticket_category
        ).exclude(pk=self.pk)
        for other in others:
            other.is_active = False
            other.save(update_fields=["is_active"])

    def get_form(
        self,
        data=None,
        files=None,
        remove_filefields=False,
        remove_datafields=False,
        show_conditions=False,
        **kwargs
    ):
        """
        Builds the dynamic ticket form defined by the module input fields.

        Args:
            data: Form data to bind.
            files: Uploaded files to bind.
            remove_filefields: Whether to remove the file fields from the form.
            remove_datafields: Whether to remove the non-file fields from the form.
            show_conditions: Whether to show the category conditions in the form.
            **kwargs: Accepts current_user, passed to the form.

        Returns:
            The DynamicForm instance.
        """
        ticket_input_list = self.ticketcategoryinputlist_set.all().order_by(
            "ordinamento"
        )

        # Static method of BaseDynamicForm
        constructor_dict = BaseDynamicForm.build_constructor_dict(
            ticket_input_list)

        custom_params = {}
        custom_params["show_conditions"] = show_conditions
        custom_params["category_owner"] = self.ticket_category
        custom_params["subject_initial"] = self.ticket_category.name
        custom_params["subject_max_length"] = Ticket._meta.get_field('subject').max_length
        custom_params["description_initial"] = self.ticket_category.description
        custom_params["current_user"] = kwargs.get("current_user")
        custom_params["lang"] = settings.LANGUAGE_CODE

        # get_form(): class method of BaseDynamicForm
        form = BaseDynamicForm.get_form(
            class_obj=DynamicForm,
            constructor_dict=constructor_dict,
            custom_params=custom_params,
            data=data,
            files=files,
            remove_filefields=remove_filefields,
            remove_datafields=remove_datafields,
        )

        return form

    def __str__(self):
        return "{}".format(self.name)


# Solo gli utenti Amministratori (lato frontend) possono
# definire i Form di inserimento per ogni categoria di ticket
class TicketCategoryInputList(DynamicFieldMap):
    """
    Classe per la generazione dinamica di forms di inserimento ticket
    """

    category_module = models.ForeignKey(
        TicketCategoryModule, on_delete=models.CASCADE)

    class Meta:
        verbose_name = _("Modulo di inserimento")
        verbose_name_plural = _("Moduli di inserimento")
        ordering = ["ordinamento"]

    @staticmethod
    def field_exist(module, field_name):
        """
        Checks whether a module has a field with the given name (case insensitive).

        Returns:
            The field name if the field exists, False otherwise.
        """
        field = TicketCategoryInputList.objects.filter(
            category_module=module, name__iexact=field_name
        ).first()
        if field:
            return field_name
        return False


class Ticket(SavedFormContent):
    """
    Ticket
    """

    code = models.CharField(max_length=255, unique=True, default=uuid.uuid4)
    subject = models.CharField(max_length=255)
    description = models.TextField()
    created = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        related_name="created_by_user",
    )
    compiled = models.DateTimeField(null=True, blank=True)
    compiled_by = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="compiled_by_user",
    )
    input_module = models.ForeignKey(
        TicketCategoryModule, on_delete=models.PROTECT)
    is_closed = models.BooleanField(default=False)
    closed_date = models.DateTimeField(blank=True, null=True)
    assigned_date = models.DateTimeField(blank=True, null=True)
    closed_by = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="closed_by_user",
    )
    closing_reason = models.TextField(blank=True, null=True)
    closing_status = models.IntegerField(
        choices=CLOSING_LEVELS, null=True, blank=True)
    priority = models.IntegerField(choices=PRIORITY_LEVELS, default=0)

    # ticket type = notification
    is_notification = models.BooleanField(
        _("Richiesta di tipo Notifica"), default=False
    )

    # protocol
    protocol_number = models.CharField(blank=True, default="", max_length=32)
    protocol_nrecord = models.CharField(blank=True, default="", max_length=255)
    protocol_url = models.CharField(blank=True, default="", max_length=255)
    protocol_date = models.DateTimeField(
        help_text=_("Quando la richiesta è stata protocollata"),
        blank=True, null=True
    )
    draft = models.BooleanField(default=False)

    class Meta:
        ordering = [
            "is_closed",
            "priority",
            "-created",
            "code",
        ]
        verbose_name = _("Ticket")
        verbose_name_plural = _("Ticket")
        indexes = [
            models.Index(fields=["is_closed"]),
            models.Index(fields=["priority"]),
            models.Index(fields=["created"]),
            models.Index(fields=["priority", "created"]),
            models.Index(fields=["draft", "is_closed"]),
        ]

    @property
    def taken_date(self):
        """Returns the taken date of the last assignment that has been taken, if any."""
        return TicketAssignment.objects.filter(
            ticket=self, taken_date__isnull=False
        ).values_list("taken_date", flat=True).last()

    def serialize(self):
        """Returns a dict representation of the ticket, with form data, attachments and assigned offices."""
        _offices = [{
                "name": i.name
        } for i in self.get_assigned_to_offices()
        ]
        data = dict(
            code = self.code,
            subject = self.subject,
            description = self.description,
            created = self.created.timestamp() if self.created else "",
            created_by = self.created_by.__str__(),
            compiled = self.compiled.timestamp() if self.compiled else "",
            compiled_by = self.compiled_by.__str__(),
            is_closed = self.is_closed,
            closed_date = self.closed_date.timestamp() if self.closed_date else "",
            closed_by = self.closed_by.__str__(),
            closing_reason = self.closing_reason,
            closing_status = self.closing_status,
            protocol_number = self.protocol_number,
            protocol_date = self.protocol_date,
            category = self.get_category().name,
            form = self.get_modulo_compilato(),
            url = self.get_url(),
            attachments = self.get_allegati_dict(),
            assigned_office = _offices,
            is_closable = self.is_closable(),
            has_been_taken = self.has_been_taken()
        )
        return data

    def get_category(self):
        """Returns the category of the ticket input module."""
        return self.input_module.ticket_category

    def get_folder(self):
        """
        Returns ticket attachments folder path
        """
        folder = f"{TICKET_ATTACHMENT_FOLDER}/{self.get_year()}/{self.code}"
        return folder

    def compress_modulo_compilato(self, check_length=True):
        """
        Compresses the compiled form data to base64 and saves it.

        Args:
            check_length: If True, compresses only data longer than
                TICKET_MIN_DIGITS_TO_COMPRESS.
        """
        # if check on length is abled and length is short
        if (
            check_length and
            not len(self.modulo_compilato) > TICKET_MIN_DIGITS_TO_COMPRESS
        ):
            return
        self.modulo_compilato = compress_text_to_b64(
            self.modulo_compilato).decode()
        self.save(update_fields=["modulo_compilato"])

    def get_modulo_compilato(self):
        """Returns the compiled form data as a dict, decompressing it if needed."""
        try:
            json_dict = json.loads(decompress_text(self.modulo_compilato))
        except:
            json_dict = json.loads(self.modulo_compilato)
        return json_dict

    @staticmethod
    def get_user_ticket_per_day(user, date=None):
        """
        Returns the non-draft tickets created by the user in a day.

        Args:
            user: The ticket creator.
            date: The day to check; defaults to today.
        """
        dt = date if date else timezone.now().date()
        tickets = Ticket.objects.filter(
            created_by=user, 
            created__contains=dt,
            draft=False
        )
        return tickets

    def get_url(self, structure=None):
        """
        if structure is present means that the requested url is for
        management
        """
        if structure:
            return reverse(
                "uni_ticket:manage_ticket_url_detail",
                kwargs={"ticket_id": self.code,
                        "structure_slug": structure.slug},
            )

        return reverse("uni_ticket:ticket_detail", kwargs={"ticket_id": self.code})

    @staticmethod
    def number_limit_reached_by_user(user):
        """Returns True if the user has reached the daily ticket limit (0 means no limit)."""
        # that's for tests override_settings
        _max = getattr(settings, "MAX_DAILY_TICKET_PER_USER", MAX_DAILY_TICKET_PER_USER)
        if _max == 0:
            return False
        today_tickets = Ticket.get_user_ticket_per_day(user=user).count()
        if today_tickets < _max:
            return False
        return True

    @staticmethod
    def existent_open_ticket(user, ticket_category):
        """Returns True if the user has a not closed ticket of the given category."""
        open_tickets = Ticket.objects.filter(
            created_by=user,
            input_module__ticket_category=ticket_category,
            is_closed=False,
        )
        return True if open_tickets else False

    def get_year(self):
        """Returns the creation year of the ticket."""
        return self.created.year

    def is_open(self, user=None):
        """
        Returns True if the ticket is not closed and has been taken.

        Args:
            user: If given, the ticket must have been taken by this user.
        """
        if self.is_closed:
            return False
        elif not self.has_been_taken(user=user):
            return False
        return True

    def check_if_owner(self, user):
        """
        Returns True if the given user created or compiled the ticket.
        """
        if not user:
            return False
        if user == self.created_by or user == self.compiled_by:
            return True
        return False

    def get_owners_html(self):
        """Returns an HTML list of creator and compiler, or just the creator if there is no compiler."""
        if self.compiled_by:
            return (
                '<span style="white-space:nowrap">'
                "- {} </span>"
                "<br>"
                '<span style="white-space:nowrap">'
                "- {}</span>".format(self.created_by, self.compiled_by)
            )
        return self.created_by

    def get_owners(self):
        """
        Returns the ticket owners (creator and, if present, compiler).

        A compiler who is also the creator is listed once.
        """
        if not self.created_by: return []
        owners = [self.created_by]
        if self.compiled_by and self.compiled_by != self.created_by:
            owners.append(self.compiled_by)
        return owners

    def get_allegati_dict(self, ticket_dict=None):
        """
        Returns the attachments dict of the ticket.

        Args:
            ticket_dict: Ticket data dict to read the attachments from; if
                empty, the compiled form data is used.
        """
        if ticket_dict is None:
            ticket_dict = {}
        allegati_dict = {}
        if ticket_dict:
            allegati_dict = ticket_dict.get(settings.ATTACHMENTS_DICT_PREFIX)
        else:
            # json_dict = json.loads(self.get_modulo_compilato())
            json_dict = self.get_modulo_compilato()
            allegati_dict = get_as_dict(compiled_module_json=json_dict).get(
                settings.ATTACHMENTS_DICT_PREFIX
            )
        return allegati_dict or {}

    def get_form_module(self):
        """
        Returns the input module used to compile the ticket.
        """
        return self.input_module

    def compiled_form(
        self, files=None, remove_filefields=True, remove_datafields=False
    ):
        """
        Returns the compiled form without attachments.
        """
        modulo = self.get_form_module()
        if not modulo:
            return None
        extra_datas = {}
        extra_datas[TICKET_SUBJECT_ID] = self.subject
        extra_datas[TICKET_DESCRIPTION_ID] = self.description
        form = SavedFormContent.compiled_form(
            data_source=json.dumps(self.get_modulo_compilato()),
            extra_datas=extra_datas,
            files=files,
            remove_filefields=remove_filefields,
            remove_datafields=remove_datafields,
            form_source=modulo,
        )
        return form

    def save_data(self, subject, description, ticket_dict):
        """
        Sets subject, description and compiled form data of the ticket.

        The ticket is not saved.

        Args:
            ticket_dict: Form data dict; subject and description keys are
                excluded from the compiled data.
        """
        self.subject = subject
        self.description = description
        set_as_dict(
            self,
            ticket_dict,
            fields_to_pop=[TICKET_SUBJECT_ID, TICKET_DESCRIPTION_ID],
        )

    # TODO: please do not nest HTML code in the model ...
    # HTML representation of status
    def get_status(self):
        """Returns the HTML badges of the ticket status (draft, closed with closing status, open or assigned)."""
        if self.draft:
            status = _('<span class="badge bg-info">Bozza</span>')
            if self.is_closed: 
                status += " " + _('<span class="badge bg-success">Chiusa</span>')
            return status
        if self.is_closed:
            # if is a notification ticket
            if self.is_notification or not self.closed_by:
                return _('<span class="badge bg-success">Chiusa</span>')
            # normal ticket
            status_literal = dict(CLOSING_LEVELS).get(self.closing_status)
            html = _(
                '<span class="badge bg-success">Chiusa</span> '
                '<span class="badge bg-{}">{}</span>'
            )
            if self.closing_status == -1:
                html = html.format("danger", status_literal)
            elif self.closing_status == 0:
                html = html.format("warning", status_literal)
            elif self.closing_status == 1:
                html = html.format("success", status_literal)
            elif self.closing_status == 2:
                html = html.format("secondary", status_literal)
            return "{}<br><small>{}</small>".format(html, self.closed_by)
        if not self.has_been_taken():
            return _('<span class="badge bg-danger">Aperta</span>')
        return _('<span class="badge bg-warning">Assegnata</span> {}' "").format(
            self.taken_by_html_list()
        )

    # TODO: please do not nest HTML code in the model ...
    # for datatables (show icons)
    def get_status_table(self):
        """Returns the HTML status of the ticket for datatables, with icons for the closing status."""
        if self.draft:
            status = _('<span class="badge bg-info">Bozza</span>')
            if self.is_closed: 
                status += " " + _('<span class="badge bg-success">Chiusa</span>')
            return status
        if self.is_closed:
            # if is a notification ticket
            if self.is_notification or not self.closed_by:
                return _('<span class="badge bg-success">Chiusa</span>')
            # normal ticket
            status_literal = dict(CLOSING_LEVELS).get(self.closing_status)

            # get svg file from static
            static_icon = static("svg/sprites.svg")

            html = _(
                '<span class="badge bg-success">Chiusa</span> '
                '<svg class="icon icon-xs {}">'
                "<title>{}</title>"
                '<use xlink:href="{}#{}"></use>'
                "</svg>"
            )

            if self.closing_status == -1:
                html = html.format(
                    "icon-danger", status_literal, static_icon, "it-close-circle"
                )
            elif self.closing_status == 0:
                html = html.format(
                    "icon-warning", status_literal, static_icon, "it-warning-circle"
                )
            elif self.closing_status == 1:
                html = html.format(
                    "icon-success", status_literal, static_icon, "it-check-circle"
                )
            elif self.closing_status == 2:
                html = html.format(
                    "icon-secondary", status_literal, static_icon, "it-minus-circle"
                )
            return "{}<br><small>{}</small>".format(html, self.closed_by)
        if not self.has_been_taken():
            return _('<span class="badge bg-danger">Aperta</span>')
        return _('<span class="badge bg-warning">Assegnata</span> {}' "").format(
            self.taken_by_html_list()
        )

    def update_log(self, user, is_public=True, note="", send_mail=True, mail_msg=""):
        """
        Logs a change on the ticket and optionally notifies the owners by email.

        Args:
            user: The user who made the change.
            is_public: Whether the log entry is visible to the ticket owners.
            note: The log message.
            send_mail: Whether to email the owners (only for public entries).
            mail_msg: Email message; defaults to note.

        Returns:
            The created Log entry, or False if no user is given.
        """
        if not user:
            return False
        if is_public and send_mail:
            # Send mail to ticket owners
            d = {
                "hostname": settings.HOSTNAME,
                "user": self.created_by,
                "message": mail_msg or note,
                "ticket": self,
            }
            m_subject = _(
                "{} - richiesta {} aggiornata"
            ).format(settings.HOSTNAME, self)
            # Start send mail to ticket owner
            send_custom_mail(
                subject=m_subject,
                recipients=self.get_owners(),
                body=TICKET_UPDATED,
                params=d,
            )
            # End send mail to ticket owner

        log = Log.objects.create(
            user_id=user.pk,
            content_type_id=ContentType.objects.get_for_model(self).pk,
            object_id=self.pk,
            # max_length of object_repr (like LogEntryManager.log_action)
            object_repr=self.__str__()[:200],
            action_flag=CHANGE,
            change_message=note,
            is_public=is_public,
        )
        return log

    def get_assigned_to_offices(
        self, office_active=True, structure=None, ignore_follow=True
    ):
        """
        Returns to wicth offices ticket is assigned
        """
        assignments = TicketAssignment.objects.filter(ticket=self)
        if not ignore_follow:
            assignments = assignments.filter(follow=True)
        offices = []
        for assignment in assignments:
            office = assignment.office
            if structure and not office.organizational_structure == structure:
                continue
            if not office_active:
                offices.append(office)
            elif office.is_active:
                offices.append(office)
        return offices

    def get_assigned_to_structures(self, ignore_follow=True):
        """
        Returns to wich structures ticket is assigned
        """
        offices = self.get_assigned_to_offices(
            office_active=False, ignore_follow=ignore_follow
        )
        structures = []
        for office in offices:
            struct = office.organizational_structure
            if struct not in structures:
                structures.append(struct)
        return structures

    def add_competence(self, office, user, note=None):
        """
        Adds a new competent office for the ticket management.
        """
        competence = TicketAssignment.objects.filter(
            ticket=self, office=office).first()
        if competence:
            return False
        new_competence = TicketAssignment(
            ticket=self, office=office, note=note, assigned_by=user
        )

        # if user that transfer competence is a destination office operator
        # he takes competence in destination office
        if OrganizationalStructureOfficeEmployee.objects.filter(
            employee=user, office=office
        ):
            new_competence.taken_by = user
            new_competence.taken_date = timezone.localtime()

        new_competence.save()
        return new_competence

    def block_competence(
        self, user, structure, allow_readonly=True, selected_office=None
    ):
        """
        Stops the following of the ticket by some offices of a structure.

        If selected_office is managed by the user, only that office is
        affected; otherwise operators affect their own offices and managers
        all the structure offices. Default offices are skipped when
        allow_readonly is True.

        Args:
            user: The user requesting the action.
            structure: The organizational structure.
            allow_readonly: If True, offices keep following the ticket in
                read-only mode; if False, they stop following it.
            selected_office: The single office to act on.

        Returns:
            The list of affected offices, or False if the user is a simple user.
        """
        usertype = get_user_type(user, structure)
        if usertype == "user":
            return False

        offices_to_disable = []

        if selected_office and user_manage_office(user, selected_office):
            if not selected_office.is_default:
                competence = TicketAssignment.objects.filter(
                    ticket=self, office=selected_office, taken_date__isnull=False
                ).first()
                # the office may not be assigned or may not have taken the ticket
                if competence:
                    competence.follow = allow_readonly
                    competence.readonly = allow_readonly
                    competence.save(update_fields=["follow", "readonly"])
            offices_to_disable.append(selected_office)
        else:
            offices = self.get_assigned_to_offices(
                office_active=False, structure=structure
            )

            if usertype == "operator":
                for office in offices:
                    # default office can't be unassigned
                    if office.is_default:
                        continue
                    office_employee = (
                        OrganizationalStructureOfficeEmployee.objects.filter(
                            employee=user, office=office
                        )
                    )
                    if office_employee:
                        offices_to_disable.append(office)
            elif usertype == "manager":
                offices_to_disable = offices
            for off in offices_to_disable:
                # default office can't be unassigned
                if off.is_default and allow_readonly:
                    continue
                competence = TicketAssignment.objects.filter(
                    ticket=self, office=off, taken_date__isnull=False
                ).first()
                if not competence or not competence.follow:
                    continue
                competence.follow = allow_readonly
                competence.readonly = allow_readonly
                competence.save(update_fields=["follow", "readonly"])
        return offices_to_disable

    def get_dependences(self):
        """Returns the Ticket2Ticket relations in which this ticket is the subordinate one."""
        t2t_list = Ticket2Ticket.objects.filter(subordinate_ticket=self).all()
        return t2t_list

    def get_task(self):
        """Returns the list of tasks of the ticket."""
        task = []
        ticket_task = Task.objects.filter(ticket=self).all()
        for t in ticket_task:
            task.append(t)
        return task

    def blocks_some_ticket(self):
        """Returns the subordinate tickets that depend on this ticket."""
        dependences = []
        t2t_list = Ticket2Ticket.objects.filter(main_ticket=self).all()
        for t2t in t2t_list:
            dependences.append(t2t.subordinate_ticket)
        return dependences

    def is_closable(self):
        """Returns True if the ticket is taken, not draft, not closed and all its main tickets and tasks are closed."""
        if self.draft:
            return False
        if not self.has_been_taken():
            return False
        if self.is_closed:
            return False
        dependences = self.get_dependences()
        task_list = self.get_task()
        if not dependences and not task_list:
            return True
        for dependence in dependences:
            if not dependence.main_ticket.is_closed:
                return False
        for task in task_list:
            if not task.is_closed:
                return False
        return True

    def is_valid(self):
        """Returns True if the ticket has no attachments data or its empty file fields pass form validation."""
        json_dict = self.get_modulo_compilato()
        ticket_dict = get_as_dict(json_dict)
        if settings.ATTACHMENTS_DICT_PREFIX not in ticket_dict:
            return True
        allegati = ticket_dict.get(settings.ATTACHMENTS_DICT_PREFIX)
        # valido solo i campi File vuoti del form
        # evito di validare tutti gli altri campi, sicuramente corretti
        form = self.compiled_form(
            files=None, remove_filefields=allegati, remove_datafields=True
        )
        if form.is_valid():
            return True
        return False

    def get_priority(self):
        """Returns the label of the ticket priority."""
        # return dict(PRIORITY_LEVELS).get(str(self.priority))
        return dict(PRIORITY_LEVELS).get(self.priority)

    def _check_assignment_privileges(self, queryset):
        """
        Returns the follow/readonly privileges given by a set of assignments.

        Args:
            queryset: The TicketAssignment queryset to check.

        Returns:
            A dict with follow True and readonly False if at least one
            assignment is not read-only, or False if the queryset is empty.
        """
        if not queryset.exists():
            return False
        if queryset.filter(readonly=False).exists():
            readonly_value = False
        else:
            readonly_value = True
        d = {"follow": True, "readonly": readonly_value}
        return d
        # return json.loads(d)

    def is_followed_in_structure(self, structure, taken=False):
        """
        Checks whether the ticket is followed by an active office of the structure.

        Args:
            taken: If True, considers only assignments already taken.

        Returns:
            The privileges dict from _check_assignment_privileges, or False.
        """
        if not structure:
            return False
        assignment = TicketAssignment.objects.filter(
            ticket=self,
            office__organizational_structure=structure,
            office__is_active=True,
            follow=True,
        )
        if taken:
            assignment = assignment.filter(taken_date__isnull=False)
        return self._check_assignment_privileges(assignment)

    def is_followed_by_office(self, office, taken=False):
        """
        Checks whether the ticket is followed by the given active office.

        Args:
            taken: If True, considers only assignments already taken.

        Returns:
            The privileges dict from _check_assignment_privileges, or False.
        """
        if not office:
            return False
        assignment = TicketAssignment.objects.filter(
            ticket=self, office=office, office__is_active=True, follow=True
        )
        if taken:
            assignment = assignment.filter(taken_date__isnull=False)
        return self._check_assignment_privileges(assignment)

    def is_followed_by_one_of_offices(self, offices):
        """
        Checks whether the ticket is followed by one of the given offices.

        Returns:
            The privileges dict from _check_assignment_privileges, or False.
        """
        if not offices:
            return False
        assignment = TicketAssignment.objects.filter(
            ticket=self, office__in=offices, follow=True
        )
        return self._check_assignment_privileges(assignment)

    def has_been_taken(
        self, user=None, follow=True, exclude_readonly=False, structure=None
    ):
        """
        Returns True if at least one assignment of the ticket has been taken.

        Uses the prefetched assignments when available, to avoid a query.

        Args:
            user: If given, the assignment must have been taken by this user.
            follow: If True, considers only followed assignments.
            exclude_readonly: If True (with follow), excludes read-only
                assignments.
            structure: If given, considers only offices of this structure.
        """
        # se ticketassignment_set è già stato prefetchato (es. datatables),
        # evitiamo una query aggiuntiva filtrando in Python la cache
        if 'ticketassignment_set' in getattr(self, '_prefetched_objects_cache', {}):
            assignments = [a for a in self.ticketassignment_set.all()
                          if a.taken_date is not None]
            if follow:
                assignments = [a for a in assignments if a.follow]
                if exclude_readonly:
                    assignments = [a for a in assignments if not a.readonly]
            if structure:
                assignments = [a for a in assignments
                               if a.office.organizational_structure_id == structure.pk]
            if user:
                assignments = [a for a in assignments if a.taken_by_id == user.pk]
            return bool(assignments)

        q_base = Q(ticket=self, taken_date__isnull=False)
        q_follow = Q()
        q_readonly = Q()
        q_structure = Q()
        q_user = Q()
        # assignments = TicketAssignment.objects.filter(
            # ticket=self, taken_date__isnull=False
        # )
        if follow:
            q_follow = Q(follow=True)
            # assignments = assignments.filter(follow=True)
            if exclude_readonly:
                q_readonly = Q(readonly=False)
                # assignments = assignments.filter(readonly=False)
        if structure:
            q_structure = Q(office__organizational_structure=structure)
            #assignments = assignments.filter(
            #    office__organizational_structure=structure)
        if user:
            q_user = Q(taken_by=user)
            # assignments = assignments.filter(taken_by=user)
        assignments = TicketAssignment.objects.filter(q_base,
                                                      q_follow,
                                                      q_readonly,
                                                      q_structure,
                                                      q_user)
        return True if assignments.exists() else False

    def has_been_taken_by_user(
        self, user, follow=True, exclude_readonly=False, structure=None
    ):
        """Returns True if the ticket has been taken by the user (see has_been_taken)."""
        if not user:
            return False
        return self.has_been_taken(user=user,
                                   follow=follow,
                                   exclude_readonly=exclude_readonly,
                                   structure=structure)

    def taken_by_html_list(self):
        """Returns an HTML list of the assigned offices with the operator who took each one."""
        if 'ticketassignment_set' in getattr(self, '_prefetched_objects_cache', {}):
            assignments = self.ticketassignment_set.all()
        else:
            assignments = TicketAssignment.objects\
                                          .filter(ticket=self)\
                                          .select_related('office',
                                                          'taken_by',
                                                          'office__organizational_structure')
        elements = ""
        for assignment in assignments:
            assignment.taken_by or _("Da assegnare")
            element = "<li><small><b>{}</b></small>: ".format(
                assignment.office)
            if assignment.taken_by:
                element += "<small>{}</small></li>".format(assignment.taken_by)
            else:
                element += '<span class="badge bg-danger">{}</span></li>'.format(
                    _("Da assegnare")
                )
            elements += element
        return "<ul>{}</ul>".format(elements)

    def take(self, user, structure, assigned_by=None, strictly_assigned=False):
        """
        Takes the untaken assignments of the structure whose office the user manages.

        Args:
            user: The operator who takes the ticket.
            structure: The organizational structure.
            assigned_by: If given, is stored as assigner and the assignment
                creation date is reset.
            strictly_assigned: Passed to user_manage_office.
        """
        assignments = TicketAssignment.objects.filter(
            ticket=self, office__organizational_structure=structure
        )
        for assignment in assignments:
            if (
                user_manage_office(
                    user=user,
                    office=assignment.office,
                    strictly_assigned=strictly_assigned,
                )
                and not assignment.taken_date
            ):
                assignment.taken_date = timezone.localtime()
                assignment.taken_by = user
                if assigned_by:
                    assignment.assigned_by = assigned_by
                    assignment.created = timezone.localtime()
                assignment.save()

    def is_untaken_by_user_offices(self, user, structure):
        """Returns the offices of the structure managed by the user whose assignment has not been taken yet."""
        assignments = TicketAssignment.objects.filter(
            ticket=self, office__organizational_structure=structure
        )
        offices = []
        for assignment in assignments:
            if (
                user_manage_office(user, assignment.office)
                and not assignment.taken_date
            ):
                offices.append(assignment.office)
        return offices

    def close(self, user:get_user_model(), motivazione:str):
        """
        Closes the ticket and saves closing data.

        Args:
            user: The user who closes the ticket.
            motivazione: The closing reason.
        """
        self.is_closed = True
        self.closing_reason = motivazione
        self.closed_date = timezone.localtime()
        self.closed_by = user
        self.save(
            update_fields=[
                "is_closed",
                "closing_reason",
                "closed_date",
                "closed_by"
            ]
        )

    def __str__(self):
        return "{} ({})".format(self.subject, self.code)


class TicketCategoryDefaultReply(models.Model):
    """Predefined reply text that operators can use for tickets of a category."""

    ticket_category = models.ForeignKey(
        TicketCategory, on_delete=models.CASCADE)
    text = models.TextField()
    created = models.DateTimeField(auto_now_add=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["-created"]
        verbose_name = _("Risposta predefinita")
        verbose_name_plural = _("Risposte predefinite")

    def __str__(self):
        return self.text[:80] + ".."


class TicketAssignment(TimeStampedModel):
    """
    Ufficio di competenza per la gestione Ticket
    """

    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE)
    office = models.ForeignKey(
        OrganizationalStructureOffice, on_delete=models.PROTECT)
    note = models.TextField(blank=True, null=True)
    assigned_by = models.ForeignKey(
        get_user_model(), on_delete=models.PROTECT, null=True
    )
    taken_date = models.DateTimeField(null=True, blank=True)
    taken_by = models.ForeignKey(
        get_user_model(),
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="taken_by_operator",
    )
    follow = models.BooleanField(default=True)
    readonly = models.BooleanField(default=False)

    class Meta:
        unique_together = ("ticket", "office")
        ordering = ["created"]
        indexes = [
            models.Index(fields=["office", "follow"]),
            models.Index(fields=["taken_date"]),
            # models.Index(fields=["ticket", "office"]),
        ]
        # indexes = [models.Index(fields=["office_id", "follow"])]
        verbose_name = _("Competenza Ticket")
        verbose_name_plural = _("Competenza Ticket")

    @staticmethod
    def get_ticket_per_structure(structure,
                                 follow_check=True,
                                 closed=None,
                                 taken=None,
                                 taken_by=None,
                                 priority_first=True,
                                 ticket_codes=None):
        """
        Returns the ids of the tickets assigned to active offices of a structure.

        Args:
            structure: The organizational structure.
            follow_check: If True, considers only followed assignments.
            closed: If not None, filters by ticket closed status.
            taken: If not None, filters by taken/untaken assignments.
            taken_by: If given, filters by the operator who took the ticket.
            priority_first: If True, orders by priority before creation date.
            ticket_codes: If given, filters by ticket codes.

        Returns:
            A distinct values list of ticket ids.
        """
        if ticket_codes is None:
            ticket_codes = []
        q_base = Q(office__organizational_structure=structure,
                   office__is_active=True)

        if follow_check:
            q_base &= Q(follow=True)

        if closed is not None:
            q_base &= Q(ticket__is_closed=closed)

        if taken is not None:
            q_base &= Q(taken_date__isnull=not taken)

        if taken_by:
            q_base &= Q(taken_by=taken_by)

        if ticket_codes:
            q_base &= Q(ticket__code__in=ticket_codes)

        ordering_list = ["ticket__priority", "-ticket__created"]
        if not priority_first:
            ordering_list.remove("ticket__priority")

        tickets = TicketAssignment.objects\
        .filter(
            q_base
        ).values_list("ticket__pk", flat=True)\
        .order_by(*ordering_list)\
        .distinct()

        return tickets

    @staticmethod
    def get_ticket_in_office_list(offices_list,
                                  follow_check=True,
                                  closed=None,
                                  taken=None,
                                  taken_by=None,
                                  priority_first=True,
                                  ticket_codes=None):
        """
        Returns the ids of the tickets assigned to the given active offices.

        Args:
            offices_list: The offices to check.
            follow_check: If True, considers only followed assignments.
            closed: If not None, filters by ticket closed status.
            taken: If not None, filters by taken/untaken assignments.
            taken_by: If given, filters by the operator who took the ticket.
            priority_first: If True, orders by priority before creation date.
            ticket_codes: If given, filters by ticket codes.

        Returns:
            A distinct values list of ticket ids.
        """
        if ticket_codes is None:
            ticket_codes = []
        q_base = Q(office__in=offices_list, office__is_active=True)

        if closed is not None:
            q_base &= Q(ticket__is_closed=closed)

        if taken is not None:
            q_base &= Q(taken_date__isnull=not taken)

        if follow_check:
            q_base &= Q(follow=True)

        if taken_by:
            q_base &= Q(taken_by=taken_by)

        if ticket_codes:
            q_base &= Q(ticket__code__in=ticket_codes)

        ordering_list = ["ticket__priority", "-ticket__created"]
        if not priority_first:
            ordering_list.remove("ticket__priority")

        tickets = TicketAssignment.objects.filter(
            q_base,
        ).values_list("ticket__pk", flat=True)\
        .order_by(*ordering_list)\
        .distinct()

        return tickets

    def save(self, *args, **kwargs):
        """Saves the assignment and sets the ticket assigned_date to the taken date if not set yet."""
        super().save(*args, **kwargs)
        if not self.ticket.assigned_date:
            self.ticket.assigned_date = self.taken_date
            self.ticket.save()

    def __str__(self):
        return "{} - {}".format(self.ticket, self.office)


class TicketReply(models.Model):
    """
    Cronologia Domande/Riposte utente-agente
    """

    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL,
                              on_delete=models.PROTECT)
    structure = models.ForeignKey(
        OrganizationalStructure, on_delete=models.SET_NULL, null=True, blank=True
    )
    subject = models.CharField(max_length=255)
    text = models.TextField()
    attachment = models.FileField(
        upload_to=_attachment_upload,
        null=True,
        blank=True,
        max_length=255,
        validators=[validate_file_extension,
                    validate_file_size,
                    validate_file_length],
    )
    created = models.DateTimeField(auto_now_add=True)
    read_by = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="ticket_replies_read_by",
    )
    read_date = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["ticket", "created"]
        verbose_name = _("Domande/Risposte Ticket")
        verbose_name_plural = _("Domande/Risposte Ticket")

    def serialize(self):
        """Returns a dict representation of the message, with the attachment file name."""
        return dict(
            subject = self.subject,
            text = self.text,
            attachment = os.path.basename(self.attachment.name) if self.attachment else "",
            created = self.created.timestamp() if self.created else "",
        )

    @staticmethod
    def get_unread_messages_count(ticket_ids, by_operator=False):
        """
        Checks whether the tickets have unread messages.

        Args:
            ticket_ids: The ticket ids to check.
            by_operator: If True, checks messages sent by operators;
                otherwise messages sent by users.

        Returns:
            True if at least one unread message exists (despite the name,
            not a count).
        """
        # show messages sent by operator
        q_base = Q(ticket__pk__in=ticket_ids,
                   read_date__isnull=True,)
        if by_operator:
            return TicketReply.objects.filter(q_base,
                                              structure__isnull=False).exists()
        # show messages sent by user
        return TicketReply.objects.filter(q_base,
                                          structure__isnull=True).exists()


    def get_folder(self):
        """
        Returns ticket attachments folder path
        """
        ticket_folder = self.ticket.get_folder()
        folder = "{}/{}".format(
            ticket_folder, TICKET_MESSAGES_ATTACHMENT_SUBFOLDER
        )
        return folder

    def __str__(self):
        return "{} - {}".format(self.subject, self.ticket)


class Ticket2Ticket(models.Model):
    """
    Dipendenza Ticket da altri Ticket
    Lo Subordinate non può essere chiuso se ci sono Main da risolvere
    """

    main_ticket = models.ForeignKey(
        Ticket, on_delete=models.CASCADE, related_name="main"
    )
    subordinate_ticket = models.ForeignKey(
        Ticket, on_delete=models.CASCADE, related_name="subordinate"
    )
    note = models.TextField(blank=True, null=True)

    class Meta:
        unique_together = ("subordinate_ticket", "main_ticket")
        ordering = ["subordinate_ticket", "main_ticket"]
        verbose_name = _("Dipendenza Ticket")
        verbose_name_plural = _("Dipendenze Ticket")

    @staticmethod
    def main_is_already_used(ticket):
        """Returns True if the ticket depends on at least one not closed main ticket."""
        relations = Ticket2Ticket.objects.filter(subordinate_ticket=ticket)
        if not relations:
            return False
        for relation in relations:
            main = relation.main_ticket
            if not main.is_closed:
                return True
        return False

    def __str__(self):
        return "{} - {}".format(self.subordinate_ticket, self.main_ticket)


class AbstractTask(models.Model):
    """Abstract model with the common fields of tasks."""

    subject = models.CharField(max_length=255)
    code = models.CharField(max_length=255, unique=True)
    description = models.TextField()
    created = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        get_user_model(), on_delete=models.SET_NULL, null=True
    )
    # priority = models.IntegerField(default=0)
    priority = models.IntegerField(choices=PRIORITY_LEVELS, default=0)
    is_public = models.BooleanField(default=True)
    is_printable = models.BooleanField(default=False)
    attachment = models.FileField(
        upload_to=_attachment_upload,
        null=True,
        blank=True,
        max_length=255,
        validators=[validate_file_extension,
                    validate_file_size,
                    validate_file_length],
    )
    ordering = models.IntegerField(default=10)

    class Meta:
        abstract = True

    def get_priority(self):
        """Returns the label of the task priority."""
        return dict(PRIORITY_LEVELS).get(self.priority)


class Task(AbstractTask):
    """
    ToDo interno alla Struttura che può essere vincolante se associato
    a un Ticket (il Ticket non può essere chiuso se il task non è chiuso)
    """

    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE)
    is_closed = models.BooleanField(default=False)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="task_closed_by_user",
    )
    closed_date = models.DateTimeField(blank=True, null=True)
    closing_reason = models.TextField(blank=True, null=True)
    closing_status = models.IntegerField(
        choices=CLOSING_LEVELS, null=True, blank=True)
    closing_attachment = models.FileField(
        upload_to=_attachment_upload,
        null=True,
        blank=True,
        max_length=255,
        validators=[validate_file_extension,
                    validate_file_size,
                    validate_file_length],
    )

    class Meta:
        ordering = ["ordering", "created"]
        verbose_name = _("Task")
        verbose_name_plural = _("Task")

    def update_log(self, user, is_public=True, note=""):
        """
        Logs a change on the task.

        Args:
            user: The user who made the change.
            is_public: Whether the log entry is publicly visible.
            note: The log message.

        Returns:
            The created Log, or False if user is empty (like Ticket.update_log).
        """
        if not user:
            return False
        log = Log.objects.create(
            user_id=user.pk,
            content_type_id=ContentType.objects.get_for_model(self).pk,
            object_id=self.pk,
            # max_length of object_repr (like LogEntryManager.log_action)
            object_repr=self.__str__()[:200],
            action_flag=CHANGE,
            change_message=note,
            is_public=is_public,
        )
        return log

    def get_folder(self):
        """
        Returns ticket attachments folder path
        """
        ticket_folder = self.ticket.get_folder()
        folder = "{}/{}/{}".format(
            ticket_folder, TICKET_TASK_ATTACHMENT_SUBFOLDER, self.code
        )
        return folder

    def get_basic_status(self):
        """Returns the HTML badge of the task status (open or closed)."""
        if self.is_closed:
            return _('<span class="badge bg-success">Chiusa</span>')
        return _('<span class="badge bg-danger">Aperta</span>')

    def get_status(self):
        """Returns the HTML badges of the task status, with closing status and closer if closed."""
        if self.is_closed:
            status_literal = dict(CLOSING_LEVELS).get(self.closing_status)

            html = _(
                '<span class="badge bg-success">Chiusa</span> '
                '<span class="badge bg-{}">{}</span>'
            )
            if self.closing_status == -1:
                html = html.format("danger", status_literal)
            elif self.closing_status == 0:
                html = html.format("warning", status_literal)
            elif self.closing_status == 1:
                html = html.format("success", status_literal)
            elif self.closing_status == 2:
                html = html.format("secondary", status_literal)
            return "{} <small>{}</small>".format(html, self.closed_by)
        return _('<span class="badge bg-danger">Aperta</span>')

    def __str__(self):
        return self.subject


class Task2Ticket(models.Model):
    """
    Dipendenza Ticket da Task
    """

    ticket = models.ForeignKey(Ticket, on_delete=models.PROTECT)
    task = models.ForeignKey(Task, on_delete=models.PROTECT)
    # User o Employee?
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True
    )

    class Meta:
        unique_together = ("ticket", "task")
        ordering = ["task", "ticket"]
        verbose_name = _("Dipendenza Ticket da Task")
        verbose_name_plural = _("Dipendenze Ticket da Task")

    def __str__(self):
        return "{} - {}".format(self.task, self.ticket)


class TicketCategoryCondition(models.Model):
    """Condition (clause) shown to users when opening a ticket of a category."""

    category = models.ForeignKey(TicketCategory, on_delete=models.CASCADE)
    title = models.CharField(max_length=255, blank=False, null=False)
    text = models.TextField(blank=False, null=False)
    ordinamento = models.PositiveIntegerField(blank=True, default=0)
    attachment = models.FileField(
        upload_to=_attachment_upload,
        null=True,
        blank=True,
        max_length=255,
        validators=[validate_file_extension,
                    validate_file_size,
                    validate_file_length],
    )
    is_printable = models.BooleanField(
        _("Visibile nella versione stampabile"), default=False
    )
    is_collapsable = models.BooleanField(_("Collassabile"), default=True)
    is_active = models.BooleanField(_("Visibile agli utenti"), default=True)

    class Meta:
        ordering = ("ordinamento",)
        verbose_name = _("Clausola tipologia di richiesta ticket")
        verbose_name_plural = _("Clausole tipologia di richiesta ticket")

    def get_folder(self):
        """
        Returns ticket attachments folder path
        """
        category_folder = self.category.get_folder()
        return "{}/{}".format(category_folder, CATEGORY_CONDITIONS_ATTACHMENT_SUBFOLDER)

    def __str__(self):
        return "({}) {}".format(self.category, self.title)


class TicketCategoryTask(AbstractTask):
    """
    ToDo interno alla Struttura che può essere vincolante se associato
    a un Ticket (il Ticket non può essere chiuso se il task non è chiuso)
    """

    category = models.ForeignKey(TicketCategory, on_delete=models.CASCADE)
    is_active = models.BooleanField(_("Visibile nei ticket"), default=False)

    class Meta:
        ordering = ["ordering", "created"]
        verbose_name = _("Task predefinito")
        verbose_name_plural = _("Task predefiniti")

    def get_folder(self):
        """
        Returns ticket attachments folder path
        """
        category_folder = self.category.get_folder()
        folder = "{}/{}/{}".format(
            category_folder, TICKET_TASK_ATTACHMENT_SUBFOLDER, self.code
        )
        return folder

    def get_attachment_folder(self):
        """
        Returns the folder of the stored attachment, which is still valid
        after a category or structure slug change, or the current task
        folder if there is no attachment.

        The stored folder is used only if it is the task folder (it ends
        with the task code, as built by get_folder() at upload time), so
        that a deletion never removes a parent folder.
        """
        if self.attachment:
            folder = os.path.dirname(self.attachment.name)
            if folder and os.path.basename(folder) == str(self.code):
                return folder
        return self.get_folder()

    def __str__(self):
        return "{} - {}".format(self.subject, self.category)


class OrganizationalStructureAlert(ExpirableModel, TimeStampedModel):
    """Alert message shown to the users of a structure within its activity window."""
    organizational_structure = models.ForeignKey(
        OrganizationalStructure, on_delete=models.CASCADE
    )
    name = models.CharField(max_length=255)
    text = models.TextField(max_length=500)
    ordinamento = models.PositiveIntegerField(blank=True, default=0)
    is_active = models.BooleanField(default=False)

    class Meta:
        ordering = ["ordinamento", "created"]
        verbose_name = _("Alert di struttura agli utenti")

    def __str__(self):
        return "{} - {}".format(self.name, self.organizational_structure)


class CompiledTicket(models.Model):
    """Precompiled ticket content reachable through a unique URL path."""
    url_path = models.CharField(max_length=255, unique=True, default=uuid.uuid4)
    content = models.TextField()
    created = models.DateTimeField(auto_now_add=True)

    @staticmethod
    def clear():
        """Deletes the precompiled tickets older than PRECOMPILED_TICKET_EXPIRE_DAYS, if set."""
        if PRECOMPILED_TICKET_EXPIRE_DAYS:
            to_clear = []
            precompiled_tickets = CompiledTicket.objects.all()
            for precompiled in precompiled_tickets:
                if (timezone.now() - precompiled.created).days >= PRECOMPILED_TICKET_EXPIRE_DAYS:
                    to_clear.append(precompiled.pk)
            entries_to_clean = CompiledTicket.objects.filter(pk__in=to_clear)
            entries_to_clean.delete()


_TICKET_OPERATOR_NOTES_VISIBILITY_LEVELS = (
    (0, _("Solo uffici della struttura attuale")),
    (1, _("Tutti gli uffici delle strutture coinvolte")),
)


class TicketOperatorNote(TimeStampedModel):
    """Internal note written by an operator on a ticket, with a visibility level."""
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL,
                              on_delete=models.PROTECT)
    structure = models.ForeignKey(OrganizationalStructure,
                                  on_delete=models.PROTECT)
    text = models.TextField()
    visibility = models.IntegerField(choices=_TICKET_OPERATOR_NOTES_VISIBILITY_LEVELS,
                                     default=0)

    class Meta:
        ordering = ('created',)

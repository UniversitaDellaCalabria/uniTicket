import base64
import datetime
import csv
import io
import logging
import magic
import operator
import os
import random
import re
import shutil
import uuid
import zipfile
import zlib

from django.apps import apps
from django.conf import settings
from django.contrib.auth import REDIRECT_FIELD_NAME
from django.core.mail import send_mail
from django.http import HttpResponse, Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.html import strip_tags
from django.utils.translation import gettext_lazy as _

from django_form_builder import dynamic_fields
from django_form_builder.utils import format_field_name

from organizational_area.models import (
    OrganizationalStructure,
    OrganizationalStructureOffice,
    OrganizationalStructureOfficeEmployee,
    UserManageOrganizationalStructure,
)

from uni_ticket.emails import render_email_html
from uni_ticket.settings import (
    EMPLOYEE_ATTRIBUTE_LABEL,
    EMPLOYEE_ATTRIBUTE_NAME,
    MSG_FOOTER,
    MSG_HEADER,
    OPERATOR_PREFIX,
    SUMMARY_EMPLOYEE_EMAIL,
    SUPER_USER_VIEW_ALL,
    USER_ATTRIBUTE_NAME,
)


logger = logging.getLogger(__name__)


def base_context(context):
    """Adds the DEFAULT_BASE_TEMPLATE setting to the context as 'base_template' and returns it."""
    context['base_template'] = getattr(settings,
                                       'DEFAULT_BASE_TEMPLATE',
                                       '')
    return context


def compress_text_to_b64(text):
    """Returns a compressed and b64 encoded string"""
    if isinstance(text, str):
        text = text.encode()
    return base64.b64encode(zlib.compress(text))


def decompress_text(b64text):
    """Returns a decompressed string"""
    if isinstance(b64text, str):
        b64text = b64text.encode()
    return zlib.decompress(base64.b64decode(b64text))


def custom_message(request, message="", structure_slug="", status=None):
    """
    Renders a page with a custom message.

    Args:
        request: The current HttpRequest.
        message: The message to show.
        structure_slug: Structure slug, added to the context.
        status: HTTP status code of the response.

    Returns:
        The rendered page.
    """
    return render(
        request,
        "custom_message.html",
        base_context({"avviso": message, "structure_slug": structure_slug}),
        status=status,
    )


def user_manage_something(user):
    """
    Tells us if the user is a manager or operator in some structure/office
    """
    if not user:
        return False
    if SUPER_USER_VIEW_ALL and user.is_superuser:
        structures = OrganizationalStructure.objects.filter(is_active=True)
    else:
        osoe = OrganizationalStructureOfficeEmployee
        employee_offices = osoe.objects.filter(
            employee=user, office__is_active=True)
        if not employee_offices:
            return False
        structures = []
        for eo in employee_offices:
            structure = eo.office.organizational_structure
            if structure.is_active and structure not in structures:
                structures.append(structure)
    return sorted(structures, key=operator.attrgetter("name"))


def user_is_manager(user, structure):
    """
    Returns True if user is a manager for the structure
    """
    if not user or not structure:
        return False
    if SUPER_USER_VIEW_ALL and user.is_superuser:
        return True
    umos = UserManageOrganizationalStructure
    user_structure_manager = umos.objects.filter(
        user=user, organizational_structure=structure
    ).exists()
    if not user_structure_manager:
        return False
    return user_is_in_default_office(user, structure)


def user_is_in_default_office(user, structure):
    """
    Returns True is user is assigned to structure default office
    """
    if not user or not structure:
        return False
    if SUPER_USER_VIEW_ALL and user.is_superuser:
        return True
    osoe = OrganizationalStructureOfficeEmployee
    return osoe.objects.filter(
        employee=user,
        office__organizational_structure=structure,
        office__is_default=True,
    ).exists()


def user_is_operator(user, structure):
    """
    Returns OrganizationalStructureOfficeEmployee queryset
    if user is a operator of an office for the structure
    """
    if not user or not structure:
        return False
    osoe = OrganizationalStructureOfficeEmployee
    oe = osoe.objects.filter(
        employee=user,
        office__organizational_structure=structure,
        office__is_active=True,
    )
    if oe:
        return oe


def user_manage_office(user, office, strictly_assigned=False):
    """
    Returns True if user is a operator of an office for the structure
    """
    if not user:
        return False
    if not office:
        return False
    if not office.is_active:
        return False
    # If user is an operator of structure's default office,
    # than he can manage tickets of other offices too
    if not strictly_assigned and user_is_in_default_office(
        user, office.organizational_structure
    ):
        return True
    osoe = OrganizationalStructureOfficeEmployee
    return osoe.objects.filter(employee=user, office=office).exists()


def get_user_type(user, structure=None):
    """
    Returns user-type in ticket system hierarchy
    """
    if not structure:
        return "user"
    if user_is_manager(user, structure):
        return "manager"
    if user_is_operator(user, structure):
        return "operator"
    return "user"


def get_path(folder):
    """
    Builds a MEDIA_ROOT path
    """
    return "{}/{}".format(settings.MEDIA_ROOT, folder)


def delete_file(file_name, path=settings.MEDIA_ROOT):
    """
    Deletes a file from disk
    """
    file_path = "{}/{}".format(path, file_name)
    try:
        os.remove(file_path)
        return path
    except Exception:
        return False


def delete_directory(path):
    """
    Deletes a ticket attachments directory from disk
    """
    path = "{}/{}".format(settings.MEDIA_ROOT, path)
    try:
        shutil.rmtree(path)
        return path
    except Exception:
        # logger.error("Error removing folder{}".format(path))
        return False


def save_file(f, path, nome_file):
    """
    Saves a file on disk
    """
    file_path = "{}/{}".format(path, nome_file)

    if not os.path.exists(os.path.dirname(file_path)):
        os.makedirs(os.path.dirname(file_path))
    with open(file_path, "wb") as destination:
        for chunk in f.chunks():
            destination.write(chunk)


def download_file(path, nome_file):
    """
    Downloads a file
    """
    file_path = "{}/{}".format(path, nome_file)

    if os.path.exists(file_path):
        mime = magic.Magic(mime=True)
        content_type = mime.from_file(file_path)
        with open(file_path, "rb") as fh:
            response = HttpResponse(fh.read(), content_type=content_type)
            response["Content-Disposition"] = "inline; filename=" + os.path.basename(
                file_path
            )
            return response
    raise Http404


def download_field_file(field_file):
    """
    Downloads the file of a FileField from the path stored in the
    database, which stays valid when the folder computed by get_folder()
    changes (e.g. after a category or structure slug change).
    """
    return download_file(os.path.dirname(field_file.path),
                         os.path.basename(field_file.name))


def format_slugged_name(field_name, capitalize=True):
    """
    Makes a string slugged
    """
    f = field_name.replace("_", " ")
    if capitalize:
        return f.capitalize()
    return f


def visible_tickets_to_user(user,
                            structure,
                            office_employee,
                            closed=None,
                            taken=None,
                            taken_by=None,
                            priority_first=True):
    """
    Returns a list of tickets that are visible to user
    """
    model = apps.get_model("uni_ticket", "TicketAssignment")
    if user_is_in_default_office(user, structure):
        tickets = model.get_ticket_per_structure(structure=structure,
                                                 closed=closed,
                                                 taken=taken,
                                                 taken_by=taken_by,
                                                 priority_first=priority_first)
        return tickets
    offices = []
    for oe in office_employee:
        if oe.office not in offices:
            offices.append(oe.office)
    tickets = model.get_ticket_in_office_list(offices_list=offices,
                                              closed=closed,
                                              taken=taken,
                                              taken_by=taken_by,
                                              priority_first=priority_first)
    return tickets


def office_can_be_disabled(office):
    """
    Returns True if the office can be disabled.

    The default office can't be disabled, and neither an office that is the
    only active one following (and not in read-only mode) one of its tickets:
    those tickets would remain without management.

    Args:
        office: The office.
    """
    if not office:
        return False
    if office.is_default:
        return False
    model = apps.get_model("uni_ticket", "TicketAssignment")
    office_tickets = model.objects.filter(
        office=office,
        # ticket__is_closed=False,
        follow=True,
    ).values_list("ticket", flat=True)
    for ticket in office_tickets:
        other_offices_for_ticket = model.objects.filter(
            office__is_active=True, ticket=ticket, follow=True, readonly=False
        ).exclude(office=office)
        if not other_offices_for_ticket.exists():
            return False
    return True


def office_can_be_deleted(office):
    """
    Returns True if office can be deleted
    """
    if not office:
        return False
    if office.is_default:
        return False
    model = apps.get_model("uni_ticket", "TicketAssignment")
    if model.objects.filter(office=office).exists():
        return False
    return True


def uuid_code():
    """
    Returns a short uuid code
    """
    return uuid.uuid4().hex

# Not used!
# def ticket_summary_dict():
# """
# returns a dictionary with {office_obj: [list of assigned tickets {subject, url}],}
# for every office
# """
# model = apps.get_model('uni_ticket', 'Ticket')
# tickets = model.objects.exclude(is_closed=True)
# assign_model = apps.get_model('uni_ticket', 'TicketAssignment')

# summary_dict = dict()
# offices = OrganizationalStructureOffice.objects.filter(is_active=True)
# for office in offices:
# assignments = assign_model.objects.filter(office=office,
# follow=True,
# ticket__is_closed=False)
# if not summary_dict.get(office):
# summary_dict[office] = []

# for ticket in assignments:
# summary_dict[office].append({'subject': ticket.ticket.subject,
# 'url': ticket.ticket.get_url(structure=office.organizational_structure)})
# return summary_dict


def ticket_user_summary_dict(user):
    """
    Returns the open tickets followed (not in readonly) by the offices of the user.

    Operators get only their offices, managers all the structure offices.

    Returns:
        A dict {structure: {office: [{"subject", "code", "url"}, ...]}}
        without the structures with no tickets.
    """
    assign_model = apps.get_model("uni_ticket", "TicketAssignment")
    structures = OrganizationalStructure.objects.filter(is_active=True)
    d = dict()
    oso = OrganizationalStructureOffice
    osoe = OrganizationalStructureOfficeEmployee
    office_employee = osoe.objects.filter(
        employee=user
    ).values_list("office", flat=True)
    for structure in structures:
        d[structure] = {}
        user_type = get_user_type(user, structure)
        offices = oso.objects.filter(
            organizational_structure=structure, 
            is_active=True
        )
        for office in offices:
            if user_type == "operator" and office.pk not in office_employee:
                continue
            assignments = assign_model.objects.filter(
                office=office, 
                follow=True, 
                readonly=False, 
                ticket__is_closed=False
            )
            if assignments:
                d[structure][office] = []
                for assignment in assignments:
                    d[structure][office].append(
                        {
                            "subject": assignment.ticket.subject,
                            "code": assignment.ticket.code,
                            "url": assignment.ticket.get_url(structure=structure),
                        }
                    )
        if not d[structure]:
            del d[structure]
    return d


def send_summary_email(users=None):
    """
    Sends to each user an email with the summary of the open tickets.

    Args:
        users: The users to notify.

    Returns:
        A dict with the "success" and "failed" lists of users.
    """
    if users is None:
        users = []
    failed = []
    success = []
    for user in users:
        if not user.email:
            failed.append(user)
            continue
        msg = []
        ticket_sum = 0
        assignments_dict = ticket_user_summary_dict(user)
        ticket_code_list = []
        for structure in assignments_dict:
            if not assignments_dict[structure]:
                continue
            msg.append("{}:\n".format(structure))
            for office in assignments_dict[structure]:
                msg.append(
                    "{} tickets in {}:\n".format(
                        len(assignments_dict[structure][office]), office.name
                    )
                )
                for ticket in assignments_dict[structure][office]:
                    if ticket["code"] not in ticket_code_list:
                        ticket_sum += 1
                        ticket_code_list.append(ticket["code"])
                    msg.append(
                        " - {} (http://{}{})\n".format(
                            ticket["subject"], settings.HOSTNAME, ticket["url"]
                        )
                    )
            msg.append("\n")

        d = {
            "opened_ticket_number": ticket_sum,
            "tickets_per_office": "".join(msg),
            "hostname": settings.HOSTNAME,
            "user": user,
        }
        m_subject = _("{} - ticket summary").format(settings.HOSTNAME)

        sent = send_custom_mail(
            subject=m_subject,
            recipients=[user],
            body=SUMMARY_EMPLOYEE_EMAIL,
            params=d,
        )
        if not sent:
            failed.append(user)
        else:
            success.append(user)

    return {"success": success, "failed": failed}


def user_offices_list(office_employee_queryset):
    """
    Returns the distinct offices of an office employee queryset.

    Returns:
        A list of offices.
    """
    if not office_employee_queryset:
        return []
    offices = []
    for oe in office_employee_queryset:
        if oe.office not in offices:
            offices.append(oe.office)
    return offices


# Custom email sender


def _build_mail_bodies(subject, body, params):
    """
    Wraps the body with header and footer and formats it with params.

    Returns:
        A tuple with the plain text and the HTML version of the message.
    """
    header, body, footer = [
        str(text).format(**params) for text in (MSG_HEADER, body, MSG_FOOTER)
    ]
    html = render_email_html(
        subject=subject,
        header=header,
        body=body,
        footer=footer,
        action_url=params.get("url") or params.get("ticket_url"),
    )
    return f"{header}{body}{footer}", html


def send_custom_mail(subject, recipients, body, params=None, force=False):
    """
    Sends an email to the recipients.

    Recipients without email, or with notifications disabled (unless force),
    are skipped. The body is wrapped with header and footer and formatted
    with params.

    Args:
        subject: Email subject.
        recipients: The users to notify.
        body: Email body template.
        params: Values used to format the body.
        force: If True, ignores the user email_notify setting.

    Returns:
        The send_mail result, False if there are no recipients, or None if
        no recipient has a valid email.
    """
    if params is None:
        params = {}
    if not recipients:
        return False
    recipients_list = []
    for recipient in recipients:
        if not recipient.email:
            continue
        if not force and not recipient.email_notify:
            continue
        recipients_list.append(recipient.email)

    if recipients_list:
        msg_body, html_body = _build_mail_bodies(subject, body, params)
        result = send_mail(
            subject=subject,
            message=msg_body,
            html_message=html_body,
            from_email=settings.EMAIL_SENDER,
            recipient_list=recipients_list,
            fail_silently=True,
        )
        return result


# START Roles 'get' methods


def user_is_employee(user):
    """Returns True if the user is an employee (EMPLOYEE_ATTRIBUTE_NAME attribute or method)."""
    if not user:
        return False
    attr = getattr(user, EMPLOYEE_ATTRIBUTE_NAME, False)
    if callable(attr):
        return attr()
    else:
        return attr
    # If operator in the same Structure
    # is_operator = user_is_operator(request.user, struttura)
    # If manage something. For alla structures
    # return user_manage_something(user)


def user_is_in_organization(user):
    """Returns True if the user belongs to the organization (USER_ATTRIBUTE_NAME attribute or method)."""
    if not user:
        return False
    attr = getattr(user, USER_ATTRIBUTE_NAME, False)
    if attr:
        if callable(attr):
            return attr()
        else:
            return attr
    return False


# END Roles 'get' methods


def get_text_with_hrefs(text):
    """
    Transforms a text with url in text with <a href=></a> tags
       text = ("Allora considerando quanto scritto quì "
               "https://ingoalla.it/sdfsd/.well-known/ini.php?sdf=3244&df23=FDS3_ "
               "dovresti piuttosto - se vuoi - andare qui "
               "http://rt4t.ty/546-546-56546 oppure "
               "https://mdq.auth.unical.it:8000/entities/https%3A%2F%2Fidp.unical.it%2Fidp%2Fshibboleth")
    get_text_with_hrefs(text)
    """
    new_text = "".join([ch for ch in text])
    href_tmpl = '<a target="{}" href="{}">{}</a>'
    regexp = re.compile(r"https?://[\.A-Za-z0-9\-\_\:\/\?\&\=\+\%]*", re.I)
    for ele in re.findall(regexp, text):
        target = str(random.random())[2:]
        a_value = href_tmpl.format(target, ele, ele)
        new_text = new_text.replace(ele, a_value)
    return new_text


def get_datetime_delta(days):
    """Returns the datetime of the given number of days ago, at midnight."""
    delta_date = timezone.now() - datetime.timedelta(days=days)
    return delta_date.replace(hour=0, minute=0, second=0)


def disable_expired_items(items):
    """Disables the items whose validity has expired."""
    for item in items:
        item.disable_if_expired()


def export_input_module_csv(
    module,
    ticket_codes_list=None,
    file_name="export.csv",
    delimiter =',',
    quotechar ='"',
    quoting=csv.QUOTE_ALL
):
    """
    Exports the tickets of an input module as a CSV file.

    Columns include ticket and users data and one column per module field
    (complex fields are split in their sub-fields).

    Args:
        module: The category input module.
        ticket_codes_list: If not empty, exports only these tickets.
        file_name: Name of the attachment.
        delimiter: CSV delimiter.
        quotechar: CSV quote char.
        quoting: CSV quoting mode.

    Returns:
        An HttpResponse with the CSV file, or False if there are no tickets.
    """
    if ticket_codes_list is None:
        ticket_codes_list = []

    module.ticket_category

    head = [
        "unique_id",
        "created",
        "compiled_by",
        "compiled_by_taxpayer_id",
        "compiled_by_email",
        f"compiled_by_{EMPLOYEE_ATTRIBUTE_NAME}",
        f"compiled_by_{USER_ATTRIBUTE_NAME}",
        "created_by",
        "taxpayer_id",
        "email",
        EMPLOYEE_ATTRIBUTE_NAME,
        USER_ATTRIBUTE_NAME,
        "is_closed",
        "closed_date",
        "closed_by",
        "closing_reason",
        "status",
        "subject",
        "description"
     ]
    custom_head = []
    fields = apps.get_model("uni_ticket", "TicketCategoryInputList").objects.filter(
        category_module=module
    )

    for field in fields:
        # need to include in export sub_fields of complex fields
        # (django form builder)
        # get django form builder field calss
        form_field = getattr(dynamic_fields, field.field_type)
        # if field is complex and is not a formset
        if form_field.is_complex and not field.field_type == "CustomComplexTableField":
            # get sub_fields and use it's label
            sub_fields = form_field(label=field.name).get_fields()
            # append every sub_field in CSV columns
            for sub_field in sub_fields:
                custom_head.append(sub_field.name)
                head.append(sub_field.name)
        else:
            custom_head.append(field.name)
            head.append(field.name)
    csv_file = HttpResponse(content_type="text/csv")
    csv_file["Content-Disposition"] = 'attachment; filename="{}"'.format(
        file_name)
    writer = csv.writer(
        csv_file,
        delimiter=delimiter,
        quotechar=quotechar,
        quoting=quoting
    )

    writer.writerow(head)
    richieste = apps.get_model("uni_ticket", "Ticket").objects.filter(
        input_module=module
    )

    if ticket_codes_list:
        richieste = richieste.filter(code__in=ticket_codes_list)

    if not richieste:
        return False

    for richiesta in richieste:
        content = richiesta.get_modulo_compilato()

        status = strip_tags(richiesta.get_status())
        row = [
            richiesta.code,
            # richiesta.compiled,
            richiesta.created,
            richiesta.compiled_by,
            getattr(richiesta.compiled_by, 'taxpayer_id', None),
            getattr(richiesta.compiled_by, 'email', None),
            getattr(richiesta.compiled_by, EMPLOYEE_ATTRIBUTE_NAME, None),
            getattr(richiesta.compiled_by, USER_ATTRIBUTE_NAME, None),
            richiesta.created_by or _('Utente anonimo'),
            getattr(richiesta.created_by, 'taxpayer_id', None),
            getattr(richiesta.created_by, 'email', None),
            getattr(richiesta.created_by, EMPLOYEE_ATTRIBUTE_NAME, None),
            getattr(richiesta.created_by, USER_ATTRIBUTE_NAME, None),
            richiesta.is_closed,
            richiesta.closed_date if richiesta.is_closed else None,
            richiesta.closed_by if richiesta.is_closed else None,
            richiesta.closing_reason if richiesta.is_closed else None,
            status,
            richiesta.subject,
            richiesta.description
        ]

        for column in custom_head:
            name = format_field_name(column)
            match_list = ""
            for_index = 0
            formset_index = 0
            for k, v in content.items():
                found = re.search(settings.FORMSET_REGEX.format(name), k)
                if found:
                    if for_index != 0:
                        match_list += "\n"
                    if int(found.group("index")) > formset_index:
                        match_list += "\n"
                        formset_index += 1
                    for_index += 1
                    match_list += "{}: {}".format(found.group("name"), v)
            if match_list:
                row.append(match_list)
            else:
                row.append(content.get(name, ""))
        writer.writerow(row)
    return csv_file


def export_category_zip(category, ticket_codes_list=None):
    """
    Exports the tickets of a category as a zip with a CSV file per input module.

    Args:
        category: The ticket category.
        ticket_codes_list: If not empty, exports only these tickets.

    Returns:
        An HttpResponse with the zip file.
    """
    if ticket_codes_list is None:
        ticket_codes_list = []
    output = io.BytesIO()
    f = zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED)

    try:
        input_modules = apps.get_model(
            "uni_ticket", "TicketCategoryModule"
        ).objects.filter(ticket_category=category)
        for module in input_modules:
            csv_file = export_input_module_csv(
                module=module, ticket_codes_list=ticket_codes_list
            )
            if csv_file:
                file_name = "{}_MOD_{}_{}.csv".format(
                    category.name.replace("/", "_"),
                    module.created.strftime("%Y-%m-%d_%H-%M-%S"),
                    module.name.replace("/", "_"),
                )
                f.writestr(file_name, csv_file.content)
    except Exception as e:
        logger.error("Error export category {}: {}".format(category, e))

    f.close()
    response = HttpResponse(output.getvalue(), content_type="application/zip")
    response["Content-Disposition"] = 'attachment; filename="{}.zip"'.format(
        category.name.replace("/", "_")
    )
    return response


def redirect_after_login(fullpath):
    """
    Redirects to the login page with the given path as redirect parameter.

    Args:
        fullpath: The path to go back to after login.

    Returns:
        A redirect response.
    """
    _sep = "?"
    if _sep in settings.LOGIN_URL:
        _sep = "&"
    redirect_url = "{}{}{}={}".format(
        settings.LOGIN_URL, _sep,
        REDIRECT_FIELD_NAME, fullpath
    )
    return redirect(redirect_url)


def querydict_to_dict(querydict):
    """
    Converts a QueryDict to a dict.

    Keys with a single value get the value, the others the list of values.
    Dicts are returned as they are.
    """
    if type(querydict) == dict:
        return querydict
    data = {}
    for key in querydict.keys():
        v = querydict.getlist(key)
        if len(v) == 1:
            v = v[0]
        data[key] = v
    return data


# send email to operators when new ticket is opened
def send_ticket_mail_to_operators(
    request,
    ticket,
    category,
    message_template,
    mail_params,
    office=None,
    send_to_default_office=True
):
    """
    Sends an email to the operators of an office about a ticket.

    If no office is given, the category office is used. If the office has no
    operators to notify, the structure default office operators are used
    (if send_to_default_office).

    Args:
        request: The current HttpRequest.
        ticket: The ticket.
        category: The ticket category.
        message_template: Email body template.
        mail_params: Values used to format the body.
        office: Destination office.
        send_to_default_office: If True, falls back to the default office operators.
    """
    if not office:
        office = category.organizational_office
        structure = category.organizational_structure
    else:
        structure = office.organizational_structure

    m_subject = f"{settings.HOSTNAME} - {category}"
    recipients = OrganizationalStructureOfficeEmployee.objects.filter(
        office=office,
        employee__is_active=True,
        employee__email_notify=True
    ).values_list('employee__email', flat=True)

    # if no operators in office, get default office operators
    if not recipients and send_to_default_office:
        recipients = OrganizationalStructureOfficeEmployee.objects.filter(
            office__organizational_structure=structure,
            office__is_default=True,
            employee__is_active=True,
            employee__email_notify=True
        ).values_list('employee__email', flat=True)

    if recipients:
        mail_params["user"] = OPERATOR_PREFIX
        msg_body, html_body = _build_mail_bodies(
            m_subject, message_template, mail_params
        )
        result = send_mail(
            subject=m_subject,
            message=msg_body,
            html_message=html_body,
            from_email=settings.EMAIL_SENDER,
            recipient_list=list(recipients),
            fail_silently=True,
        )
        logger.info(
            f"[{timezone.localtime()}] sent mail (result: {result}) "
            f"to operators for ticket {ticket}"
        )

from copy import deepcopy
import json
import logging

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core import serializers
from django.core.exceptions import BadRequest
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext_lazy as _

from rest_framework.authentication import SessionAuthentication
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework import generics
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import permissions, viewsets

from uni_ticket.dynamic_form import serialize_form
from uni_ticket.models import Ticket, TicketAssignment, TicketCategory, TicketReply
from uni_ticket.views.user import TicketAddNew, TicketClose, TicketDetail
from uni_ticket.settings import TICKET_CREATE_BUTTON_NAME
from uni_ticket.utils import user_is_manager, user_is_operator, visible_tickets_to_user

from organizational_area.models import OrganizationalStructure

from .. serializers import (
    GroupSerializer,
    OrganizationalStructureSerializer,
    TicketCategorySerializer,
    TicketSerializer,
    UserSerializer
)

from . generic import *


logger = logging.getLogger(__name__)


class TicketAPIView(TicketAPIBaseView):
    """
    Creates a new ticket.

    self.legacy_view.title is a TicketCategory object that checks the permissions
    over the request object.

        - allow_anonymous
        - allow_employee
        - allow_guest
        - allow_user
        - allow_spid_cie
        - allowed_to_user
        - allowed_users
        - allowed_users_lists
    """

    def build_response(self) -> dict:
        """
        returns the dictionary for the JSON response
        """
        _messages = self.get_messages()
        return(
            dict(
                # We may do it but ... it's crazy! :-)
                # uniticket_html_page = legacy_response.content,
                name = self.legacy_view.title.name,
                description = self.legacy_view.title.description,
                protocol_required = self.legacy_view.title.protocol_required,
                slug = self.legacy_view.title.slug,
                messages = _messages,
                conditions = json.loads(
                    serializers.serialize(
                        'json', self.legacy_view.title.ticketcategorycondition_set.all()
                    )
                ),
                form = serialize_form(self.legacy_view.form)
            )
        )

    def dispatch(self, request, *args, **kwargs):
        """Binds a legacy TicketAddNew view to the request, then dispatches it."""
        self.legacy_view = TicketAddNew()
        self.legacy_view.request = request
        return super().dispatch(request, *args, **kwargs)

    def raise_legacy_error(self, legacy_response):
        """
        raises the API exception matching a denied legacy view response
        """
        if legacy_response.status_code == 302:
            raise PermissionDenied(
                {
                    "redirect_url": legacy_response.url,
                    "messages": self.get_messages()
                }
            )
        detail = {
            "detail": self.legacy_view.error_message,
            "messages": self.get_messages()
        }
        if legacy_response.status_code == 404:
            raise NotFound(detail)
        if legacy_response.status_code == 400:
            raise ValidationError(detail)
        raise PermissionDenied(detail)

    def get(self, request, structure_slug, category_slug):
        """
        Returns a ticket by structure_slug, category_slug
        """
        legacy_response = self.legacy_view.get(
            request=request, 
            structure_slug=structure_slug, 
            category_slug=category_slug,
            api=True
        )
        if not isinstance(legacy_response, dict):
            self.raise_legacy_error(legacy_response)
        return Response(self.build_response())

    def post(self, request, structure_slug, category_slug):
        """
        Returns a ticket by structure_slug, category_slug
        """
        # useless ... untill you don't except csrf on the legacy view ... but no.
        # request._set_post(request.data)
        request.api_data = deepcopy(request.data)
        request.api_data[TICKET_CREATE_BUTTON_NAME] = 1
        legacy_response = self.legacy_view.post(
            request=request, 
            structure_slug=structure_slug, 
            category_slug=category_slug,
            api=True
        )
        logger.debug(legacy_response)
        # denied before the form was built or before the ticket creation
        if not hasattr(self.legacy_view, "form") or self.legacy_view.error_message:
            self.raise_legacy_error(legacy_response)

        if self.legacy_view.form.errors:
            return Response(self.build_response())

        elif getattr(self.legacy_view, 'ticket_assignment', None):
            _res = self.build_response()
            _res['compiled_form'] = self.legacy_view.form.cleaned_data
            _res['status'] = {
                k: getattr(self.legacy_view.ticket, k)
                for k in ("code", "created", "is_closed", "protocol_number", "protocol_nrecord", "protocol_date")
            }
            if self.legacy_view.ticket.created_by:
                _res['status']["created_by"] = self.legacy_view.ticket.created_by.__str__()
            else:
                _res['status']["created_by"] = _("Utente anonimo")
            # _res['assigned'] = self.legacy_view.ticket_assignment.__str__()
            return Response(_res)

        else:
            raise BadRequest()


class TicketAPIDetail(TicketAPIBaseView):
    """
    Shows the status of a Ticket
    """

    def dispatch(self, request, *args, **kwargs):
        """Binds a legacy TicketDetail view to the request, then dispatches it."""
        self.legacy_view = TicketDetail()
        self.legacy_view.request = request
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, ticket_uid):
        """
        Returns a ticket by structure_slug, category_slug
        """
        legacy_response = self.legacy_view.get(request, ticket_uid, api=True)
        if isinstance(legacy_response, dict):
            data = self.legacy_view.data
            for i in (
                "ticket_assignments",
                'path_allegati',
                'details',
                "ticket_form",
                "logs",
                "ticket_task"
            ):
                data.pop(i)

            ticket = data.pop("ticket")
            _messages = TicketReply.objects.filter(ticket=ticket)
            data["ticket"] = ticket.serialize()
            data["messages"] = [i.serialize() for i in _messages if i]
            return Response(data)
        if legacy_response.status_code == 404:
            raise Http404()
        if legacy_response.status_code != 200:
            raise PermissionDenied()
        else:
            raise BadRequest()


class TicketAPIListCreated(uniTicketROGenericList):
    """Lists the tickets created or compiled by the current user."""
    queryset = Ticket.objects.all()
    serializer_class = TicketSerializer

    def list(self, request, *args, **kwargs):
        """
        Lists the tickets created or compiled by the current user.

        The results are paginated if a paginator is configured.

        Args:
            request: The current HttpRequest.

        Returns:
            A Response with the serialized tickets.
        """
        if not request.user.is_authenticated:
            raise PermissionDenied()

        queryset = self.filter_queryset(
            Ticket.objects.filter(
                Q(created_by=request.user) | Q(compiled_by=request.user)
            )
        )

        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)


class TicketAPIClose(TicketAPIBaseView):
    """Closes a ticket through the legacy TicketClose view."""

    def build_response(self) -> dict:
        """
        returns the dictionary for the JSON response
        """
        return(
            dict(
                messages = self.get_messages(),
                ticket = self.legacy_view.context_data['sub_title'].serialize(),
                form = serialize_form(self.legacy_view.form)
            )
        )

    def dispatch(self, request, *args, **kwargs):
        """Binds a legacy TicketClose view to the request, then dispatches it."""
        self.legacy_view = TicketClose()
        self.legacy_view.request = request
        self.user = request.user
        return super().dispatch(request, *args, **kwargs)

    def load_ticket(self, request, ticket_id):
        """
        Loads the ticket in the legacy view and checks that it can be closed.

        The legacy view dispatch() is not called: it would run also the
        legacy handler, and its rejecting response would be ignored.

        Args:
            request: The current HttpRequest.
            ticket_id: Code of the ticket.

        Raises:
            Http404: If the ticket doesn't exist or the user isn't its
                creator or compiler (like the is_the_owner decorator).
            PermissionDenied: If the ticket can't be closed by the user
                (already closed, draft not owned, compiled only,
                protocolled).
        """
        ticket = get_object_or_404(
            Ticket,
            Q(created_by=request.user) | Q(compiled_by=request.user),
            code=ticket_id,
        )
        self.legacy_view.load_ticket(ticket_id, ticket=ticket)
        if self.legacy_view.check_closable(request):
            raise PermissionDenied(
                {
                    "detail": self.legacy_view.error_message,
                    "messages": self.get_messages(),
                }
            )

    def get(self, request, ticket_id, *args, **kwargs):
        """
        Returns the ticket and the closing form, without closing the ticket.

        Args:
            request: The current HttpRequest.
            ticket_id: Code of the ticket.

        Returns:
            A Response with the messages, the ticket and the closing form.
        """
        self.load_ticket(request, ticket_id)
        self.legacy_view.get(request=request, api=True)
        return Response(self.build_response())

    def post(self, request, ticket_id, *args, **kwargs):
        """
        Closes the ticket with the "note" closing reason.

        Args:
            request: The current HttpRequest.
            ticket_id: Code of the ticket.

        Returns:
            A Response with the messages, the ticket and the closing form.
        """
        self.load_ticket(request, ticket_id)
        request.api_data = getattr(request, "data", {})
        legacy_response = self.legacy_view.post(request=request, api=True)
        logger.debug(legacy_response)
        return Response(self.build_response())

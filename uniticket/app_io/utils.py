import json
import logging
import requests

from . models import IOLog, IOServiceTicketCategory
from . settings import *


logger = logging.getLogger(__name__)


def _callIOApi(method='get',
               endpoint='',
               key='',
               data=None):
    """
    Calls an App IO API endpoint.

    Args:
        method: The HTTP method.
        endpoint: Path appended to APP_IO_API_BASE_URL.
        key: The API key of the service.
        data: The payload, sent as JSON.

    Returns:
        A dict with the JSON response in "data" and the HTTP status in
        "status". On network errors data is empty and status is 503; if
        the response is not JSON, data is empty.
    """
    url = f'{APP_IO_API_BASE_URL}/{endpoint}'
    headers = {APP_IO_API_HEADER_KEY: key}
    try:
        response = requests.request(
            method=method,
            url=url,
            headers=headers,
            data=json.dumps(data or {}),
            timeout=5
        )
    except requests.exceptions.RequestException as e:
        logger.error(f'App IO API {url} error: {e}')
        return {
            'data': {},
            'status': 503
        }
    try:
        response_data = response.json()
    except ValueError:
        logger.error(f'App IO API {url}: not JSON response ({response.status_code})')
        response_data = {}
    return {
        'data': response_data,
        'status': response.status_code
    }


def check_user_profile(fiscal_code, service_id, service_key):
    """
    Checks whether a user accepts messages from an App IO service.

    Args:
        fiscal_code: The fiscal code of the user.
        service_id: The App IO service ID, used only in the logs.
        service_key: The API key of the service.

    Returns:
        A (allowed, error) tuple: (True, None) if the service can send
        messages to the user, otherwise False and the error detail.
    """
    # check if Io can notify user (/profiles API)
    data = {"fiscal_code": fiscal_code}
    logger.info(f'Getting App IO {fiscal_code} profile for service {service_id}')
    response = _callIOApi(
        method='post',
        key=service_key,
        endpoint=APP_IO_API_PROFILES_ENDPOINT,
        data=data
    )

    if response['status'] != 200:
        error = response['data'].get('detail', response['status'])
        logger.info(f'Error App IO {fiscal_code} profile for service {service_id}: {error}')
        return (False, error)
    if not response['data'].get('sender_allowed', 0):
        error = 'Sender not allowed by user'
        logger.info(f'Error App IO {fiscal_code} profile for service {service_id}: {error}')
        return (False, error)
    return (True, None)
    # END check if Io can notify user (/profiles API)


def send_message(ticket, subject, body, log=None):
    """
    Sends an App IO message to the creator and to the compiler of a ticket.

    Uses the active App IO service of the ticket category, after checking
    that each user accepts its messages.

    Args:
        ticket: The Ticket whose creator and compiler receive the message.
        subject: The subject of the message.
        body: The Markdown body of the message.
        log: Optional Log entry; if given, the results are stored in a
            single IOLog.

    Returns:
        A list with a dict for each recipient, with "recipient"
        ("created_by" or "compiled_by"), "message_id" and "error".
        Empty if the category has no active service or no user of the
        ticket has a fiscal code. Recipients come from
        Ticket.get_owners(), so a user who is both creator and compiler
        is notified once, as "created_by".
    """
    io_service = IOServiceTicketCategory.objects.filter(
        category=ticket.input_module.ticket_category,
        service__is_active=True,
        is_active=True
    ).select_related('service').first()

    if not io_service: return []

    # ticket owners (creator and compiler, listed once if the same user)
    # with a fiscal code: anonymous ticket or no fiscal code, nobody to notify
    recipients = [
        ('created_by' if owner == ticket.created_by else 'compiled_by',
         owner.taxpayer_id)
        for owner in ticket.get_owners()
        if owner.taxpayer_id
    ]
    if not recipients: return []

    service_id = io_service.service.service_id
    service_key = io_service.service.api_key

    results = []
    for recipient, user in recipients:
        # check App IO user profile for service
        check = check_user_profile(user, service_id, service_key)
        if not check[0]:
            message_id = None
            error_detail = check[1]
        else:
            logger.info(f'Sending App IO message {ticket.code} to {user}')
            msg_data = {
                "fiscal_code": user,
                "content": {
                    "subject": subject,
                    "markdown": body
                }
            }
            # call generic callIOApi
            response = _callIOApi(
                method='post',
                endpoint=APP_IO_API_MESSAGES_ENDPOINT,
                key=service_key,
                data=msg_data
            )
            # success
            if response['status'] == 201:
                message_id = response['data'].get('id')
                error_detail = None
                logger.info(f'App IO message sent: {ticket.code} to {user}')
            # error
            else:
                message_id = None
                error_detail = response['data'].get('detail', response['status'])
                logger.info("App IO error: " + str(error_detail))

        results.append({
            'recipient': recipient,
            'message_id': message_id,
            'error': error_detail
        })

    # one IOLog for the Log entry, with the results of all recipients
    if log:
        IOLog.objects.create(
            log=log,
            response=results
        )

    return results

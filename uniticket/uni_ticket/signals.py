from django.db.models.signals import *
from django.dispatch import receiver

from .models import *
from .utils import delete_directory, delete_file


# @receiver(pre_save, sender=TicketCategory)
# @disable_for_loaddata
# def check_if_can_be_activated(sender, instance, **kwargs):
    # """
    # Check if TicketCategory can be activated
    # """
    # if instance.is_active:
        # problem = instance.something_stops_activation()
        # if problem:
            # raise ValidationError(problem)


@receiver(pre_delete, sender=Task)
@receiver(pre_delete, sender=Ticket)
@receiver(pre_delete, sender=TicketCategory)
def delete_attachments_folder(sender, instance, *args, **kwargs):
    """
    Deletes recursively a folder
    """
    delete_directory(instance.get_folder())


@receiver(pre_delete, sender=TicketCategoryTask)
def delete_category_task_attachment_folder(sender, instance, *args, **kwargs):
    """
    Deletes recursively the folder of the category task attachment
    (the stored one, still valid after a category slug change)
    """
    delete_directory(instance.get_attachment_folder())


@receiver(pre_delete, sender=TicketCategoryCondition)
@receiver(pre_delete, sender=TicketReply)
def delete_single_attachment(sender, instance, *args, **kwargs):
    """
    Deletes a file
    """
    delete_file(file_name=instance.attachment)
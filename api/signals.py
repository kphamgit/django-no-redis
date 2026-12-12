from django.db import transaction
from django.db.models.signals import post_save, pre_save
from django.contrib.auth.models import User
from django.dispatch import receiver
from .models import Group, Profile

@receiver(post_save, sender=User)
def create_or_update_user_profile(sender, instance, created, raw=False, **kwargs):
    print("Signal triggered for User:", instance.username)
    if created:
        # Create a profile only if it doesn't already exist. Every student is in a group: the one
        # the creator chose (initial_group, set on the user before saving), or the default one.
        group = getattr(instance, "initial_group", None)
        if group is None and not instance.is_staff and not raw:
            group = Group.default()
        Profile.objects.get_or_create(user=instance, defaults={"group": group})
    else:
        # Save the profile only if it exists
        if hasattr(instance, 'profile'):
            instance.profile.save()


# A user's group changed, in the teacher app or in Django admin: tell whoever is online. (Deleting a
# group doesn't save the profiles: see group_detail in english/group_views.py.)
@receiver(pre_save, sender=Profile)
def remember_old_group(sender, instance, raw=False, **kwargs):
    instance._old_group_id = (
        Profile.objects.filter(pk=instance.pk).values_list("group_id", flat=True).first()
        if instance.pk and not raw else None
    )


@receiver(post_save, sender=Profile)
def announce_group_change(sender, instance, raw=False, update_fields=None, **kwargs):
    old = instance._old_group_id
    if raw or old == instance.group_id or (update_fields is not None and "group" not in update_fields):
        return
    from .live_groups import notify_group_changed
    username, group = instance.user.username, instance.group
    # Once it's in the database: the apps ask for the groups again when they get this.
    transaction.on_commit(lambda: notify_group_changed([username], group, had_group=old is not None))

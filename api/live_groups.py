"""Live quizzes by group. Each group (api.models.Group) can run its own live quiz at the same
time. The WebSocket server (ws-server) delivers a message only to the group it's for, so it needs
to know each user's group: that's the Redis hash USER_GROUP_KEY (username -> group key), which
sync_user_groups() rewrites from the database. A group's quiz state is in the Redis keys
live_quiz_id:<group key> and live_question_number:<group key>.

A group key is the group's id as a string, or NO_GROUP for the users who have no group."""
import json

from django.conf import settings

USER_GROUP_KEY = "user_group"
NO_GROUP = "none"


def group_key(value):
    """A valid group key from a request value ("3", 3, "none"), or None if it isn't one."""
    text = str(value).strip() if value is not None else ""
    return text if text == NO_GROUP or text.isdigit() else None


def live_quiz_key(gk):
    return f"live_quiz_id:{gk}"


def live_question_key(gk):
    return f"live_question_number:{gk}"


def sync_user_groups():
    """Rewrites the username -> group key hash from the profiles. A user missing from it has no
    group. Failures are printed, not raised: a Redis hiccup mustn't break editing users."""
    from .models import Profile

    try:
        mapping = {
            username: str(group_id)
            for username, group_id in Profile.objects.exclude(group=None).values_list("user__username", "group_id")
        }
        pipe = settings.R_CONN.pipeline()
        pipe.delete(USER_GROUP_KEY)
        if mapping:
            pipe.hset(USER_GROUP_KEY, mapping=mapping)
        pipe.execute()
    except Exception as e:
        print("sync_user_groups failed:", e)


# ---- Moving users between groups while they're logged in ----

def group_label(group):
    """"Group 2", "Group 3 (Morning class)", or "No group" for None."""
    if group is None:
        return "No group"
    label = f"Group {group.group_number}"
    return label if group.name == label else f"{label} ({group.name})"


def _has_live_quiz(group):
    try:
        return bool(settings.R_CONN.exists(live_quiz_key(str(group.pk) if group else NO_GROUP)))
    except Exception as e:
        print("_has_live_quiz failed:", e)  # no Redis, no live quiz: don't block editing users
        return False


def group_with_live_quiz(*groups):
    """The label of the first of these groups (None: the users without one) that has a live quiz
    running, or None. A user is never moved during a live quiz, neither out of a group that has one
    nor into it: they'd be left in the old group's quiz, or land halfway through the new one's. A
    quiz runs until the teacher terminates it."""
    return next((group_label(g) for g in groups if _has_live_quiz(g)), None)


def move_refused(username, old_group, new_group):
    """Why the user can't be moved now, or None when they can."""
    if old_group == new_group:
        return None
    label = group_with_live_quiz(old_group, new_group)
    return f"{username} can't be moved now: {label} has a live quiz running. Terminate it first." if label else None


def notify_group_changed(usernames, new_group, had_group):
    """Tells the WebSocket server about the users' new group and everyone online that it changed:
    the users themselves get a message, and the others' lists of online users are updated."""
    sync_user_groups()
    try:
        settings.R_CONN.publish("notifications", json.dumps({
            "message_type": "group_changed",
            "user_name": "",
            "content": {
                "users": list(usernames),
                "group_number": new_group.group_number if new_group else None,
                "group": new_group.name if new_group else "",
                "had_group": had_group,
            },
        }))
    except Exception as e:
        print("notify_group_changed failed:", e)

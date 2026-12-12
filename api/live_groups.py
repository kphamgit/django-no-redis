"""Live quizzes by group. Each group (api.models.Group) can run its own live quiz at the same
time. The WebSocket server (ws-server) delivers a message only to the group it's for, so it needs
to know each user's group: that's the Redis hash USER_GROUP_KEY (username -> group key), which
sync_user_groups() rewrites from the database. A group's quiz state is in the Redis keys
live_quiz_id:<group key> and live_question_number:<group key>.

A group key is the group's id as a string, or NO_GROUP for the users who have no group."""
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

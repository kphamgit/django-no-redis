"""The groups of students (api.models.Group), for the teacher app's Groups tab, under /english/groups/."""
from django.db.models import Count
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.models import Group


class GroupSerializer(serializers.ModelSerializer):
    user_count = serializers.IntegerField(read_only=True)  # how many users are in the group

    class Meta:
        model = Group
        fields = ["id", "name", "group_number", "user_count"]


def _with_counts():
    return Group.objects.annotate(user_count=Count("profiles"))


@api_view(["GET", "POST"])
def groups(request):
    """GET: every group, by group_number, with user_count.
    POST {name, group_number} (teachers only): a new group. 201 + the group; 400 if a field is
    missing or the number isn't a whole number."""
    if request.method == "GET":
        return Response(GroupSerializer(_with_counts(), many=True).data)
    if not request.user.is_staff:
        return Response({"error": "Teachers only."}, status=403)
    name = str(request.data.get("name") or "").strip()
    number = request.data.get("group_number")
    if not name:
        return Response({"error": "The group needs a name."}, status=400)
    try:
        number = int(str(number).strip())
    except (TypeError, ValueError):
        return Response({"error": "The group number must be a whole number."}, status=400)
    group = Group.objects.create(name=name[:100], group_number=number)
    return Response(GroupSerializer(_with_counts().get(pk=group.pk)).data, status=201)


@api_view(["DELETE"])
def group_detail(request, pk):
    """DELETE (teachers only): delete the group. 204. 409 while it still has students (every student
    is in a group: move them first) or a live quiz running. Staff in it are left without a group."""
    if not request.user.is_staff:
        return Response({"error": "Teachers only."}, status=403)
    group = Group.objects.filter(pk=pk).first()
    if group is None:
        return Response({"error": "No such group."}, status=404)
    from api.live_groups import group_with_live_quiz, notify_group_changed
    students = group.profiles.filter(user__is_staff=False).count()
    if students:
        return Response({"error": f"It still has {students} student{'' if students == 1 else 's'}. "
                                  "Move them to another group first (Users tab, Edit)."}, status=409)
    usernames = list(group.profiles.values_list("user__username", flat=True))
    label = group_with_live_quiz(group, None) if usernames else group_with_live_quiz(group)
    if label:
        return Response({"error": f"{label} has a live quiz running. Terminate it first."}, status=409)
    group.delete()
    if usernames:
        notify_group_changed(usernames, None, had_group=True)
    return Response(status=204)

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
    """DELETE (teachers only): delete the group. Its users stay, without a group. 204."""
    if not request.user.is_staff:
        return Response({"error": "Teachers only."}, status=403)
    deleted, _ = Group.objects.filter(pk=pk).delete()
    if not deleted:
        return Response({"error": "No such group."}, status=404)
    from api.live_groups import sync_user_groups
    sync_user_groups()  # its users have no group now
    return Response(status=204)

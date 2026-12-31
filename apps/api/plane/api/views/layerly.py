# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""The routes that only the Layerly key opens. Every refused request answers ``{"error": <code>}``."""

# Django imports
from django.conf import settings
from django.db.models import CharField, Exists, OuterRef, Q, Value
from django.db.models.functions import Cast, Concat

# Third party imports
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

# Module imports
from plane.api.middleware.layerly_authentication import LayerlyKeyAuthentication
from plane.api.rate_limit import ApiKeyRateThrottle
from plane.api.views.base import BaseAPIView
from plane.api.views.issue import visible_issue_q
from plane.app.permissions import ROLE
from plane.db.models import Issue, Project, ProjectMember, StateGroup, WorkItemLayerlyLink
from plane.db.models.issue import IssueRelationChoices
from plane.extensions import layerly
from plane.extensions.common import ExtensionError
from plane.utils.host import base_host

ERROR_CODES = {401: "invalid_key", 403: "not_allowed", 404: "not_found"}
TASK_LIMIT = 50


class LayerlyKeyRateThrottle(ApiKeyRateThrottle):
    """The limit of API keys, counted under the hash: Plane keeps no copy of a Layerly key, also in the cache."""

    def get_cache_key(self, request, view):
        # The key check has passed before the limit runs, so the header is there.
        return f"{self.scope}:{layerly.key_digest(request.headers['X-Api-Key'])}"


class LayerlyAPIView(BaseAPIView):
    authentication_classes = [LayerlyKeyAuthentication]
    # The authentication class refuses every request without a good key.
    permission_classes = [AllowAny]
    needs_user = True

    def get_throttles(self):
        return [LayerlyKeyRateThrottle()]

    def handle_exception(self, exc):
        if isinstance(exc, ExtensionError):
            return Response({"error": exc.code}, status=exc.http_status)
        response = super().handle_exception(exc)
        # A rate limit and a server error keep the body that every API route gives.
        if 400 <= response.status_code < 500 and response.status_code != status.HTTP_429_TOO_MANY_REQUESTS:
            response.data = {"error": ERROR_CODES.get(response.status_code, "invalid_request")}
        return response


class LayerlyCheckEndpoint(LayerlyAPIView):
    needs_user = False

    def get(self, request):
        workspace = request.auth
        return Response(
            {"workspace": {"id": str(workspace.id), "name": workspace.name, "slug": workspace.slug}},
            status=status.HTTP_200_OK,
        )


# The key opens one workspace and the request names one member of it; every lookup below is bound to both.


def _projects(request):
    membership = ProjectMember.objects.filter(project=OuterRef("pk"), member=request.user, is_active=True)
    return Project.objects.filter(Exists(membership), workspace=request.auth, archived_at__isnull=True)


def _visible(issues, user):
    seen = Issue.objects.filter(pk=OuterRef("pk")).filter(visible_issue_q(user))
    return issues.filter(Exists(seen))


def _may_change_links(user, project_id):
    """The rule of the ordinary links: admins and members of the project."""
    return ProjectMember.objects.filter(
        project_id=project_id, member=user, is_active=True, role__in=[ROLE.ADMIN.value, ROLE.MEMBER.value]
    ).exists()


def _task(issue, workspace):
    key = f"{issue.project.identifier}-{issue.sequence_id}"
    return {
        "id": str(issue.id),
        "key": key,
        "name": issue.name,
        "state": issue.state.name if issue.state else "",
        "url": f"{(settings.WEB_URL or '').rstrip('/')}/{workspace.slug}/browse/{key}/",
    }


def _linked_task(request, link_id):
    """The task of a link, for everybody who can see it. The same people may comment on it."""
    # As for ordinary comments, an archived task is not left out.
    tasks = Issue.objects.filter(
        workspace=request.auth,
        project__deleted_at__isnull=True,
        layerly_links__pk=link_id,
        layerly_links__deleted_at__isnull=True,
    )
    issue = _visible(tasks, request.user).select_related("project", "state", "workspace", "created_by").first()
    if issue is None:
        raise ExtensionError("not_found", 404)
    return issue


def _developer_task(request, linked, task_id=None):
    """The task where the work with a linked file is done.

    A file is often linked to the task of its design, which blocks the task of the developer. That one counts then.
    A linked task in progress is itself the developer's when the tasks it blocks, such as a test, wait for it.
    ``task_id`` names one of these tasks, so that a comment goes where the person was told it would go.
    """
    blocked = Issue.issue_objects.filter(
        workspace=request.auth,
        project__deleted_at__isnull=True,
        issue_relation__related_issue=linked,
        issue_relation__relation_type=IssueRelationChoices.BLOCKED_BY,
        issue_relation__deleted_at__isnull=True,
    ).exclude(state__group=StateGroup.CANCELLED.value)
    blocked = _visible(blocked, request.user).select_related("project", "state", "workspace", "created_by")
    if task_id is not None:
        found = linked if str(linked.pk) == task_id else blocked.filter(pk=task_id).first()
        if found is None:
            raise ExtensionError("not_found", 404)
        return found
    if linked.state and linked.state.group == StateGroup.STARTED.value:
        blocked = blocked.filter(state__group=StateGroup.STARTED.value)

    def rank(issue):
        group = issue.state.group if issue.state else None
        started_at, _ = layerly.started(issue)
        return (
            group == StateGroup.STARTED.value,
            group == StateGroup.COMPLETED.value,
            started_at.timestamp() if started_at else 0,
            issue.created_at,
        )

    return max(blocked, key=rank, default=linked)


def _person(user):
    return {"id": str(user.id), "name": user.display_name}


class LayerlyProjectsEndpoint(LayerlyAPIView):
    def get(self, request):
        projects = _projects(request).order_by("name").values("id", "identifier", "name")
        return Response({"projects": list(projects)}, status=status.HTTP_200_OK)


class LayerlyTasksEndpoint(LayerlyAPIView):
    def get(self, request, project_id):
        project = _projects(request).filter(pk=project_id).first()
        if project is None:
            raise ExtensionError("not_found", 404)
        search = request.query_params.get("search", "")
        if "\x00" in search:
            raise ExtensionError("invalid_request")
        issues = _visible(Issue.issue_objects.filter(project=project), request.user)
        if search:
            issues = issues.annotate(
                key=Concat(Value(f"{project.identifier}-"), Cast("sequence_id", CharField()), output_field=CharField())
            ).filter(Q(key__icontains=search) | Q(name__icontains=search))
        issues = issues.select_related("project", "state").order_by("-created_at")[:TASK_LIMIT]
        return Response({"tasks": [_task(issue, request.auth) for issue in issues]}, status=status.HTTP_200_OK)


class LayerlyTaskLinksEndpoint(LayerlyAPIView):
    def post(self, request, task_id):
        # ``Issue.objects`` keeps archived tasks: their links can still be sent again.
        tasks = Issue.objects.filter(pk=task_id, workspace=request.auth, project__deleted_at__isnull=True)
        issue = _visible(tasks, request.user).select_related("project", "state").first()
        if issue is None:
            raise ExtensionError("not_found", 404)
        if not _may_change_links(request.user, issue.project_id):
            raise ExtensionError("not_allowed", 403)
        url, name, kind = layerly.link_fields(request.data)
        exists = WorkItemLayerlyLink.objects.filter(issue=issue, url=url).exists()
        if not exists and not Issue.issue_objects.filter(pk=issue.pk).exists():
            raise ExtensionError("not_found", 404)
        link, created = layerly.save_link(issue, request.user, url, name, kind)
        return Response(
            {
                "id": str(link.id),
                "url": link.url,
                "name": link.name,
                "kind": link.kind,
                "task": _task(issue, request.auth),
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class LayerlyLinkEndpoint(LayerlyAPIView):
    def get(self, request, link_id):
        issue = _developer_task(request, _linked_task(request, link_id))
        started_at, started_by = layerly.started(issue)
        return Response(
            {
                "task": {
                    **_task(issue, request.auth),
                    "stateGroup": issue.state.group if issue.state else None,
                    "startedAt": started_at,
                    "startedBy": _person(started_by) if started_by else None,
                    "assignees": [_person(user) for user in layerly.assignees(issue)],
                }
            },
            status=status.HTTP_200_OK,
        )

    def delete(self, request, link_id):
        # The task can be deleted before its links are marked, and can have moved to another project.
        link = (
            WorkItemLayerlyLink.objects.filter(
                pk=link_id,
                workspace=request.auth,
                issue__workspace=request.auth,
                issue__deleted_at__isnull=True,
                issue__project__deleted_at__isnull=True,
            )
            .select_related("issue")
            .first()
        )
        if link is None:
            raise ExtensionError("not_found", 404)
        if not _may_change_links(request.user, link.issue.project_id):
            raise ExtensionError("not_allowed", 403)
        layerly.remove_link(link, request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class LayerlyLinkChangesEndpoint(LayerlyAPIView):
    def post(self, request, link_id):
        linked = _linked_task(request, link_id)
        change = layerly.change_fields(request.data)
        issue = _developer_task(request, linked, change["task_id"])
        comment, created = layerly.save_change(issue, request.user, change, base_host(request=request, is_app=True))
        return Response(
            {
                "id": str(comment.id),
                "url": f"{_task(issue, request.auth)['url']}#comment-{comment.id}",
                "mentioned": [_person(user) for user in layerly.mentioned(comment)],
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

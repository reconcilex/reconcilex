"""Workspace membership and authorization routes."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.audit import record_audit_event
from app.database import get_db_session
from app.dependencies import get_current_user, get_workspace_membership, require_workspace_roles
from app.models import Membership, MembershipRole, User, Workspace
from app.schemas import (
    AddMembershipRequest,
    MembershipResponse,
    UpdateMembershipRequest,
    WorkspaceResponse,
    WorkspaceWithMembershipResponse,
)

router = APIRouter(prefix="/workspaces", tags=["workspaces"])
admin_only = require_workspace_roles(MembershipRole.ADMIN)


@router.get("", response_model=list[WorkspaceWithMembershipResponse])
def list_workspaces(
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_db_session),
) -> list[WorkspaceWithMembershipResponse]:
    """List workspaces visible to the authenticated user."""
    rows = session.execute(
        select(Workspace, Membership.role)
        .join(Membership, Membership.workspace_id == Workspace.id)
        .where(Membership.user_id == current_user.id)
        .order_by(Workspace.name)
    ).all()
    return [
        WorkspaceWithMembershipResponse(
            id=workspace.id,
            name=workspace.name,
            slug=workspace.slug,
            role=role,
        )
        for workspace, role in rows
    ]


@router.get("/{workspace_id}", response_model=WorkspaceResponse)
def get_workspace(
    workspace_id: UUID,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_db_session),
) -> WorkspaceResponse:
    """Return a workspace only when the caller is a member."""
    get_workspace_membership(workspace_id, current_user, session)
    workspace = session.get(Workspace, workspace_id)
    if workspace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workspace was not found.")
    return WorkspaceResponse.model_validate(workspace)


@router.get("/{workspace_id}/members", response_model=list[MembershipResponse])
def list_members(
    workspace_id: UUID,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_db_session),
) -> list[MembershipResponse]:
    """List memberships for a workspace visible to the caller."""
    get_workspace_membership(workspace_id, current_user, session)
    memberships = session.scalars(
        select(Membership)
        .join(User, User.id == Membership.user_id)
        .where(Membership.workspace_id == workspace_id)
        .order_by(Membership.created_at)
    ).all()
    users = {user.id: user for user in session.scalars(select(User).where(User.id.in_([m.user_id for m in memberships])))}
    return [
        MembershipResponse(
            id=membership.id,
            workspace_id=membership.workspace_id,
            user_id=membership.user_id,
            role=membership.role,
            email=users[membership.user_id].email,
            display_name=users[membership.user_id].display_name,
        )
        for membership in memberships
    ]


@router.post("/{workspace_id}/members", response_model=MembershipResponse, status_code=status.HTTP_201_CREATED)
def add_member(
    workspace_id: UUID,
    payload: AddMembershipRequest,
    admin: Membership = Depends(admin_only),
    session: Session = Depends(get_db_session),
) -> MembershipResponse:
    """Allow an administrator to grant an existing user workspace access."""
    user = session.scalar(select(User).where(User.email == payload.email))
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No user exists for that email address.")
    existing = session.scalar(
        select(Membership).where(Membership.workspace_id == workspace_id, Membership.user_id == user.id)
    )
    if existing is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="User is already a workspace member.")

    membership = Membership(workspace_id=workspace_id, user_id=user.id, role=payload.role)
    session.add(membership)
    record_audit_event(
        session,
        workspace_id=workspace_id,
        actor_user_id=admin.user_id,
        event_type="membership.created",
        entity_type="membership",
        entity_id=membership.id,
        details={"user_id": str(user.id), "role": payload.role.value},
    )
    session.commit()
    session.refresh(membership)
    return _membership_response(session, membership)


@router.patch("/{workspace_id}/members/{user_id}", response_model=MembershipResponse)
def update_member_role(
    workspace_id: UUID,
    user_id: UUID,
    payload: UpdateMembershipRequest,
    admin: Membership = Depends(admin_only),
    session: Session = Depends(get_db_session),
) -> MembershipResponse:
    """Change a member role while retaining at least one administrator."""
    membership = session.scalar(
        select(Membership).where(Membership.workspace_id == workspace_id, Membership.user_id == user_id)
    )
    if membership is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Membership was not found.")
    _assert_not_removing_last_admin(session, workspace_id, membership, payload.role)
    membership.role = payload.role
    record_audit_event(
        session,
        workspace_id=workspace_id,
        actor_user_id=admin.user_id,
        event_type="membership.role_changed",
        entity_type="membership",
        entity_id=membership.id,
        details={"user_id": str(user_id), "role": payload.role.value},
    )
    session.commit()
    session.refresh(membership)
    return _membership_response(session, membership)


@router.delete("/{workspace_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_member(
    workspace_id: UUID,
    user_id: UUID,
    admin: Membership = Depends(admin_only),
    session: Session = Depends(get_db_session),
) -> Response:
    """Remove a member, preserving at least one workspace administrator."""
    membership = session.scalar(
        select(Membership).where(Membership.workspace_id == workspace_id, Membership.user_id == user_id)
    )
    if membership is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Membership was not found.")
    _assert_not_removing_last_admin(session, workspace_id, membership, None)
    record_audit_event(
        session,
        workspace_id=workspace_id,
        actor_user_id=admin.user_id,
        event_type="membership.removed",
        entity_type="membership",
        entity_id=membership.id,
        details={"user_id": str(user_id)},
    )
    session.delete(membership)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _assert_not_removing_last_admin(
    session: Session,
    workspace_id: UUID,
    membership: Membership,
    replacement_role: MembershipRole | None,
) -> None:
    if membership.role is not MembershipRole.ADMIN or replacement_role is MembershipRole.ADMIN:
        return
    admin_count = session.scalar(
        select(func.count()).select_from(Membership).where(
            Membership.workspace_id == workspace_id,
            Membership.role == MembershipRole.ADMIN,
        )
    )
    if admin_count == 1:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="A workspace must retain at least one administrator.",
        )


def _membership_response(session: Session, membership: Membership) -> MembershipResponse:
    user = session.get(User, membership.user_id)
    assert user is not None
    return MembershipResponse(
        id=membership.id,
        workspace_id=membership.workspace_id,
        user_id=membership.user_id,
        role=membership.role,
        email=user.email,
        display_name=user.display_name,
    )

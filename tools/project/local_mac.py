"""Fixed scoped effects available only inside a reviewed local release."""
from engine.project_pilot_authority import local_stage as stage
from engine.commissioned_inputs import exact_scope
from engine.permissions import PermissionDecision

OPS={
  "login_local": ["release","release.login_local",['release.prepare', 'release.promote', 'evidence.read', 'filesystem.create', 'filesystem.read', 'filesystem.write', 'approval.read', 'process.execute', 'network.local']],
  "merge_local": [
    "development",
    "git.merge_local",
    [
      "git.read",
      "git.merge",
      "git.branch",
      "git.commit",
      "process.execute",
      "filesystem.read",
      "filesystem.create",
      "filesystem.write",
      "approval.read"
    ]
  ],
  "check_local": [
    "testing",
    "testing.check_local",
    [
      "testing.execute",
      "filesystem.read",
      "filesystem.create",
      "filesystem.write",
      "approval.read"
    ]
  ],
  "assess_local": [
    "quality",
    "quality.assess_local",
    [
      "quality.assess",
      "evidence.read",
      "approval.read"
    ]
  ],
  "promote_local": [
    "release",
    "release.promote_local",
    [
      "release.prepare",
      "release.promote",
      "evidence.read",
      "filesystem.create",
      "filesystem.read",
      "filesystem.write",
      "approval.read"
    ]
  ],
  "rollback_local": [
    "release",
    "release.rollback_local",
    [
      "release.prepare",
      "release.rollback",
      "evidence.read",
      "filesystem.read",
      "filesystem.write",
      "approval.read"
    ]
  ]
}

def dispatch(payload,context,name):
    entry=stage.get()
    _,tool,permissions=OPS[name]
    scopes=exact_scope(payload,tool,permissions)
    check=context.get("_trusted_permission_check")
    def active():
        return (entry and entry[0]==payload and payload["input"]["phase"]==name and entry[1]()
                and scopes and scopes==context.get("_trusted_permission_scopes") and callable(check)
                and all(isinstance(d:=check(k,v),PermissionDecision) and d.allowed and d.reason_code=="allowed"
                        for k,v in scopes.items()))
    if not active():
        return {"status":"blocked","reason_code":"local_authority_missing"}
    try:
        result=entry[2](active)
        return {"status":"ok","reason_code":"local_step_complete","data":result}
    except ValueError as exc:
        return {"status":"blocked","reason_code":str(exc)}


def merge_local(payload,context):
    return dispatch(payload,context,"merge_local")


def check_local(payload,context):
    return dispatch(payload,context,"check_local")


def assess_local(payload,context):
    return dispatch(payload,context,"assess_local")


def promote_local(payload,context):
    return dispatch(payload,context,"promote_local")


def rollback_local(payload,context):
    return dispatch(payload,context,"rollback_local")


def login_local(payload,context):
    return dispatch(payload,context,"login_local")

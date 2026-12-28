"""Run: python test_manifestproof.py"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import manifestproof as rp

DEPLOY = """
apiVersion: apps/v1
kind: Deployment
metadata: {name: api}
spec:
  replicas: 3
  selector: {matchLabels: {app: api}}
  template:
    metadata: {labels: {app: api}}
    spec:
      containers:
      - name: api
        image: api:1
        ports: [{name: http, containerPort: 8080}]
        env: [{name: A, valueFrom: {configMapKeyRef: {name: cfg, key: a}}}]
"""
SERVICE = """
apiVersion: v1
kind: Service
metadata: {name: api}
spec: {selector: {app: api}, ports: [{port: 80, targetPort: 8080}]}
"""
CONFIG = """
apiVersion: v1
kind: ConfigMap
metadata: {name: cfg}
data: {a: "1", b: "1"}
"""
INGRESS = """
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata: {name: web}
spec: {rules: [{http: {paths: [{path: /, pathType: Prefix, backend: {service: {name: api, port: {number: 80}}}}]}}]}
"""
PDB = """
apiVersion: policy/v1
kind: PodDisruptionBudget
metadata: {name: api}
spec: {minAvailable: 2, selector: {matchLabels: {app: api}}}
"""
PVC = """
apiVersion: v1
kind: PersistentVolumeClaim
metadata: {name: data}
spec: {accessModes: [ReadWriteOnce], resources: {requests: {storage: 1Gi}}}
"""
STS = """
apiVersion: apps/v1
kind: StatefulSet
metadata: {name: db}
spec:
  replicas: 3
  serviceName: db
  selector: {matchLabels: {app: db}}
  template: {metadata: {labels: {app: db}}, spec: {containers: [{name: db, image: "db:1"}]}}
  volumeClaimTemplates: [{metadata: {name: data}, spec: {accessModes: [ReadWriteOnce], resources: {requests: {storage: 1Gi}}}}]
"""
CRD = """
apiVersion: apiextensions.k8s.io/v1
kind: CustomResourceDefinition
metadata: {name: toys.example.com}
spec: {group: example.com, scope: Namespaced, names: {plural: toys, kind: Toy}, versions: [{name: v1, served: true, storage: true}]}
"""
HPA = """
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata: {name: api}
spec: {minReplicas: 2, maxReplicas: 9, scaleTargetRef: {apiVersion: apps/v1, kind: Deployment, name: api}}
"""
ALL = [DEPLOY, SERVICE, CONFIG, INGRESS, PDB]
MOUNT = DEPLOY.replace("    spec:\n      containers:", "    spec:\n      volumes: [{name: v, persistentVolumeClaim: {claimName: data}}]\n      containers:")


def codes(old, new):
    found = rp.compare(*(rp.parse("---".join(docs)) for docs in (old, new)))
    return sorted(f"{f['code']} {f['object']}" for f in found if f["level"] != "info")


def edit(*pairs, docs=ALL):
    text = "---".join(docs)
    for a, b in pairs:
        assert a in text, a
        text = text.replace(a, b)
    return [text]


NEW_IMAGE = ("api:1", "api:2")
CASES = [
    ("nothing changes", ALL, ALL, []),
    ("new image", ALL, edit(NEW_IMAGE), []),
    ("everything is new", [], ALL, []),
    ("selector and labels", ALL, edit(("app: api", "app: web")), ["rejected Deployment/api", "traffic-gap Service/api"]),
    ("selector without its labels", ALL, edit(("spec:\n  replicas: 3\n  selector: {matchLabels: {app: api}}", "spec:\n  replicas: 3\n  selector: {matchLabels: {app: web}}")),
     ["rejected Deployment/api", "rejected Deployment/api"]),
    ("service selector typo", ALL, edit(("spec: {selector: {app: api}", "spec: {selector: {app: apy}")), ["no-traffic Service/api"]),
    ("label added to pods and service at once", ALL, edit(("labels: {app: api}", "labels: {app: api, v: b}"), ("spec: {selector: {app: api}", "spec: {selector: {app: api, v: b}")),
     ["traffic-gap Service/api"]),
    ("label added to pods only", ALL, edit(("labels: {app: api}", "labels: {app: api, v: b}")), []),
    ("workload renamed", ALL, edit(("kind: Deployment\nmetadata: {name: api}", "kind: Deployment\nmetadata: {name: api2}")), ["traffic-gap Service/api"]),
    ("port number moves", ALL, edit(("containerPort: 8080", "containerPort: 9090"), ("targetPort: 8080", "targetPort: 9090")), ["traffic-gap Service/api"]),
    ("port gets its name", ALL, edit(("targetPort: 8080", "targetPort: http")), []),
    ("port name is wrong", ALL, edit(("targetPort: 8080", "targetPort: web")), ["no-traffic Service/api"]),
    ("named port, number moves", edit(("targetPort: 8080", "targetPort: http")), edit(("targetPort: 8080", "targetPort: http"), ("8080", "9090")), []),
    ("named port is renamed", edit(("targetPort: 8080", "targetPort: http")), edit(("targetPort: 8080", "targetPort: web"), ("name: http", "name: web")), ["traffic-gap Service/api"]),
    ("service port removed", ALL, edit(("port: 80,", "port: 81,")), ["no-traffic Ingress/web"]),
    ("service removed", ALL, [DEPLOY, CONFIG, INGRESS, PDB], ["no-traffic Ingress/web"]),
    ("config removed", ALL, [DEPLOY, SERVICE, INGRESS, PDB], ["missing Deployment/api"]),
    ("config key removed", ALL, edit(('a: "1", ', "")), ["missing Deployment/api", "stale-config Deployment/api"]),
    ("used key changes", ALL, edit(('a: "1"', 'a: "2"')), ["stale-config Deployment/api"]),
    ("other key changes", ALL, edit(('b: "1"', 'b: "2"')), []),
    ("used key changes with a new image", ALL, edit(('a: "1"', 'a: "2"'), NEW_IMAGE), []),
    ("Recreate", ALL, edit(("replicas: 3", "replicas: 3\n  strategy: {type: Recreate}"), NEW_IMAGE), ["downtime Deployment/api"]),
    ("all pods unavailable", ALL, edit(("replicas: 3", "replicas: 1\n  strategy: {rollingUpdate: {maxUnavailable: 1}}"), NEW_IMAGE), ["downtime Deployment/api", "drain-blocked PodDisruptionBudget/api"]),
    ("budget blocks drains", ALL, edit(("minAvailable: 2", "minAvailable: 100%")), ["drain-blocked PodDisruptionBudget/api"]),
    ("budget covers nothing", ALL, edit(("minAvailable: 2, selector: {matchLabels: {app: api}", "minAvailable: 2, selector: {matchLabels: {app: b}")), ["uncovered PodDisruptionBudget/api"]),
    ("claim removed", [PVC], [], ["data-loss PersistentVolumeClaim/data"]),
    ("claim kept", [PVC.replace("{name: data}", "{name: data, annotations: {helm.sh/resource-policy: keep}}")], [], []),
    ("claim shrinks", [PVC], [PVC.replace("1Gi", "500Mi")], ["rejected PersistentVolumeClaim/data"]),
    ("claim grows", [PVC], [PVC.replace("1Gi", "2Gi")], []),
    ("one node volume", [MOUNT, CONFIG, PVC], [MOUNT.replace("api:1", "api:2"), CONFIG, PVC], ["stuck-rollout Deployment/api"]),
    ("claim removed but used", [MOUNT, CONFIG, PVC], [MOUNT, CONFIG], ["data-loss PersistentVolumeClaim/data", "missing Deployment/api"]),
    ("volume size in a StatefulSet", [STS], [STS.replace("1Gi", "2Gi")], ["rejected StatefulSet/db"]),
    ("StatefulSet renamed", [STS], [STS.replace("{name: db}", "{name: db2}")], ["data-loss StatefulSet/db"]),
    ("StatefulSet scales down with whenScaled", [STS], [STS.replace("replicas: 3", "replicas: 1\n  persistentVolumeClaimRetentionPolicy: {whenScaled: Delete}")], ["data-loss StatefulSet/db"]),
    ("autoscaler added", ALL, ALL + [HPA], ["drain-blocked PodDisruptionBudget/api", "scale-reset Deployment/api"]),
    ("CRD becomes a hook that Helm ignores", [CRD], [CRD.replace("{name: toys.example.com}", "{name: toys.example.com, annotations: {helm.sh/hook: crd-install}}")], ["data-loss CustomResourceDefinition/toys.example.com"]),
    ("List", ALL, [json.dumps({"apiVersion": "v1", "kind": "List", "items": [o.doc for o in rp.parse("---".join(ALL)).values()]})], []),
]


def cli(*args, cwd=None, stdin=None):
    done = subprocess.run([sys.executable, str(Path(rp.__file__).resolve()), *map(str, args)], cwd=cwd, input=stdin, capture_output=True, text=True)
    return done.returncode, done.stdout + done.stderr


def command_line():
    with tempfile.TemporaryDirectory() as folder:
        top = Path(folder)
        git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *a], cwd=top, check=True, capture_output=True)  # noqa: E731
        git("init", "-q", "-b", "main")
        (top / "k8s").mkdir()
        (top / "k8s/all.yaml").write_text("---".join(ALL + [PVC]))
        git("add", "."), git("commit", "-qm", "a"), git("checkout", "-qb", "work")
        (top / "k8s/all.yaml").write_text(edit(NEW_IMAGE)[0])
        code, out = cli("check", "k8s", "--against", "main", cwd=top)
        assert code == 1 and "data-loss" in out and "pods restart: spec.containers[api].image" in out and "1 error, 0 warnings" in out, out
        code, out = cli("check", "k8s", "--against", "main", "--allow", "data-loss:PersistentVolumeClaim/data", cwd=top)
        assert code == 0 and "0 errors" in out, out
        assert cli("check", "k8s", "--against", "main", "--allow", "data-loss:PersistentVolumeClaim/other", cwd=top)[0] == 1
        code, out = cli("check", "k8s", "--against", "nope", cwd=top)
        assert code == 2 and "Traceback" not in out, out
        code, out = cli("diff", "-", "k8s", "--format", "json", cwd=top, stdin="---".join(ALL + [PVC]))
        assert code == 1 and {f["code"] for f in json.loads(out)} == {"data-loss", "restart"}, out
        code, out = cli("diff", "-", "k8s", cwd=top, stdin="a: {")
        assert code == 2 and "not valid YAML" in out and "Traceback" not in out, out
        assert "| error `data-loss` |" in cli("diff", "-", "k8s", "--format", "markdown", cwd=top, stdin="---".join(ALL + [PVC]))[1]


def main():
    failed = 0
    for name, old, new, expected in CASES:
        got = codes(old, new)
        if got != sorted(expected):
            failed += 1
            print(f"FAIL {name}\n  expected {sorted(expected)}\n  got      {got}")
    command_line()
    print(f"{len(CASES) - failed} of {len(CASES)} cases pass, and the command line")
    return bool(failed)


if __name__ == "__main__":
    os.environ.pop("GIT_DIR", None)
    sys.exit(main())

"""Runs the examples of the demo page for real and writes results.js. Run: python docs/build_demo.py"""
import difflib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import manifestproof as rp

DEPLOY = """apiVersion: apps/v1
kind: Deployment
metadata:
  name: api
spec:
  replicas: 3
  selector:
    matchLabels:
      app: api
  template:
    metadata:
      labels:
        app: api
    spec:
      containers:
      - name: api
        image: shop/api:1.4
        ports:
        - containerPort: 8080
        env:
        - name: LIMIT
          valueFrom:
            configMapKeyRef:
              name: api
              key: limit
---
apiVersion: v1
kind: Service
metadata:
  name: api
spec:
  selector:
    app: api
  ports:
  - port: 80
    targetPort: 8080
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: api
data:
  limit: "10"
  color: blue
"""
CRD = """apiVersion: apiextensions.k8s.io/v1
kind: CustomResourceDefinition
metadata:
  name: sensors.argoproj.io
spec:
  group: argoproj.io
  scope: Namespaced
  names:
    kind: Sensor
    plural: sensors
  versions:
  - name: v1alpha1
    served: true
    storage: true
"""
JOB = """apiVersion: batch/v1
kind: Job
metadata:
  name: migrate
spec:
  template:
    spec:
      restartPolicy: Never
      containers:
      - name: migrate
        image: shop/api:1.4
"""
POD_LABEL = ("      labels:\n        app: api\n", "      labels:\n        app: api\n        tier: web\n")
ENV = DEPLOY[DEPLOY.index("        env:\n"):DEPLOY.index("---\n")]
# title, manifest, why, risky edits, how, fixed edits
EXAMPLES = [
    ("Annotate a CRD", CRD, "Helm 3 ignores the crd-install hook, so the CRD leaves the release and Helm deletes it.",
     [("  name: sensors.argoproj.io\n", "  name: sensors.argoproj.io\n  annotations:\n    helm.sh/hook: crd-install\n")],
     "Tell Helm to keep it, whatever happens to the chart later.",
     [("  name: sensors.argoproj.io\n", "  name: sensors.argoproj.io\n  annotations:\n    helm.sh/resource-policy: keep\n")]),
    ("Add a label", DEPLOY, "The Service changes at once, but the running pods do not have the new label yet.",
     [POD_LABEL, ("  selector:\n    app: api\n", "  selector:\n    app: api\n    tier: web\n")],
     "Add the label to the pods now. Use it in the Service in the next release.", [POD_LABEL]),
    ("Update a Job", JOB, "The pods of an existing Job can not change.", [("api:1.4", "api:1.5")],
     "Put the version in the name, so every release creates a new Job.", [("name: migrate\nspec", "name: migrate-1-5\nspec"), ("api:1.4", "api:1.5")]),
    ("Move a port", DEPLOY, "During the rollout, old pods still listen on the old port.",
     [("containerPort: 8080", "containerPort: 9090"), ("targetPort: 8080", "targetPort: 9090")],
     "Only name the port now. Use the name in the Service in the next release, and change the number after that.",
     [("- containerPort: 8080", "- name: http\n          containerPort: 8080")]),
    ("Change a setting", DEPLOY, "The pods read the value only when they start, and nothing restarts them.", [('limit: "10"', 'limit: "20"')],
     "Put a hash of the config in the pod annotations. The pods then restart when it changes.",
     [("      labels:\n        app: api\n", "      labels:\n        app: api\n      annotations:\n        checksum/config: 5f1c9e\n"), ('limit: "10"', 'limit: "20"')]),
    ("Clean up config", DEPLOY, "A container still reads the removed key.", [('  limit: "10"\n', "")],
     "Remove the variable that uses it as well.", [(ENV, ""), ('  limit: "10"\n', "")]),
]


def run(old, edits):
    new = old
    for a, b in edits:
        assert new.count(a) == 1, a
        new = new.replace(a, b)
    diff = [line for line in difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=2)][2:]
    return {"diff": [" ..." if line.startswith("@@") else line for line in diff], "findings": rp.compare(rp.parse(old), rp.parse(new))}


if __name__ == "__main__":
    out = [{"title": t, "why": why, "risky": run(old, risky), "how": how, "fixed": run(old, fixed)} for t, old, why, risky, how, fixed in EXAMPLES]
    (HERE / "results.js").write_text("// Written by build_demo.py\nconst DEMO = " + json.dumps(out, indent=1) + ";\n")
    for e in out:
        print(e["title"], *([(f["level"], f["code"], f["object"]) for f in e[m]["findings"]] for m in ("risky", "fixed")), sep=" | ")

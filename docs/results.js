// Written by build_demo.py
const DEMO = [
 {
  "title": "Annotate a CRD",
  "why": "Helm 3 ignores the crd-install hook, so the CRD leaves the release and Helm deletes it.",
  "risky": {
   "diff": [
    " ...",
    " metadata:",
    "   name: sensors.argoproj.io",
    "+  annotations:",
    "+    helm.sh/hook: crd-install",
    " spec:",
    "   group: argoproj.io"
   ],
   "findings": [
    {
     "level": "error",
     "code": "data-loss",
     "object": "CustomResourceDefinition/sensors.argoproj.io",
     "namespace": "default",
     "message": "every Sensor object in the cluster is removed with it",
     "fix": "Add the annotation helm.sh/resource-policy: keep (or Prune=false for Argo CD) in an earlier release to keep it."
    }
   ]
  },
  "how": "Tell Helm to keep it, whatever happens to the chart later.",
  "fixed": {
   "diff": [
    " ...",
    " metadata:",
    "   name: sensors.argoproj.io",
    "+  annotations:",
    "+    helm.sh/resource-policy: keep",
    " spec:",
    "   group: argoproj.io"
   ],
   "findings": []
  }
 },
 {
  "title": "Add a label",
  "why": "The Service changes at once, but the running pods do not have the new label yet.",
  "risky": {
   "diff": [
    " ...",
    "       labels:",
    "         app: api",
    "+        tier: web",
    "     spec:",
    "       containers:",
    " ...",
    "   selector:",
    "     app: api",
    "+    tier: web",
    "   ports:",
    "   - port: 80"
   ],
   "findings": [
    {
     "level": "error",
     "code": "traffic-gap",
     "object": "Service/api",
     "namespace": "default",
     "message": "nothing answers until the first new pod is ready: the running pods do not match the new selector, and the Service changes at once",
     "fix": "Add the new label to the pods in one release, and use it in the Service in the next."
    },
    {
     "level": "info",
     "code": "restart",
     "object": "Deployment/api",
     "namespace": "default",
     "message": "pods restart (labels and annotations only): metadata.labels.tier",
     "fix": ""
    }
   ]
  },
  "how": "Add the label to the pods now. Use it in the Service in the next release.",
  "fixed": {
   "diff": [
    " ...",
    "       labels:",
    "         app: api",
    "+        tier: web",
    "     spec:",
    "       containers:"
   ],
   "findings": [
    {
     "level": "info",
     "code": "restart",
     "object": "Deployment/api",
     "namespace": "default",
     "message": "pods restart (labels and annotations only): metadata.labels.tier",
     "fix": ""
    }
   ]
  }
 },
 {
  "title": "Update a Job",
  "why": "The pods of an existing Job can not change.",
  "risky": {
   "diff": [
    " ...",
    "       containers:",
    "       - name: migrate",
    "-        image: shop/api:1.4",
    "+        image: shop/api:1.5"
   ],
   "findings": [
    {
     "level": "error",
     "code": "rejected",
     "object": "Job/migrate",
     "namespace": "default",
     "message": "the upgrade fails: template.spec.containers[migrate].image can not change",
     "fix": "Give the Job a new name, or make it a hook."
    }
   ]
  },
  "how": "Put the version in the name, so every release creates a new Job.",
  "fixed": {
   "diff": [
    " ...",
    " kind: Job",
    " metadata:",
    "-  name: migrate",
    "+  name: migrate-1-5",
    " spec:",
    "   template:",
    " ...",
    "       containers:",
    "       - name: migrate",
    "-        image: shop/api:1.4",
    "+        image: shop/api:1.5"
   ],
   "findings": []
  }
 },
 {
  "title": "Move a port",
  "why": "During the rollout, old pods still listen on the old port.",
  "risky": {
   "diff": [
    " ...",
    "         image: shop/api:1.4",
    "         ports:",
    "-        - containerPort: 8080",
    "+        - containerPort: 9090",
    "         env:",
    "         - name: LIMIT",
    " ...",
    "   ports:",
    "   - port: 80",
    "-    targetPort: 8080",
    "+    targetPort: 9090",
    " ---",
    " apiVersion: v1"
   ],
   "findings": [
    {
     "level": "warning",
     "code": "traffic-gap",
     "object": "Service/api",
     "namespace": "default",
     "message": "port 80 now goes to 9090, but the running pods listen on 8080. Requests to them fail during the rollout",
     "fix": "Name the container port in one release, use the name as targetPort in the next, and then change the number."
    },
    {
     "level": "info",
     "code": "restart",
     "object": "Deployment/api",
     "namespace": "default",
     "message": "pods restart: spec.containers[api].ports",
     "fix": ""
    }
   ]
  },
  "how": "Only name the port now. Use the name in the Service in the next release, and change the number after that.",
  "fixed": {
   "diff": [
    " ...",
    "         image: shop/api:1.4",
    "         ports:",
    "-        - containerPort: 8080",
    "+        - name: http",
    "+          containerPort: 8080",
    "         env:",
    "         - name: LIMIT"
   ],
   "findings": [
    {
     "level": "info",
     "code": "restart",
     "object": "Deployment/api",
     "namespace": "default",
     "message": "pods restart: spec.containers[api].ports",
     "fix": ""
    }
   ]
  }
 },
 {
  "title": "Change a setting",
  "why": "The pods read the value only when they start, and nothing restarts them.",
  "risky": {
   "diff": [
    " ...",
    "   name: api",
    " data:",
    "-  limit: \"10\"",
    "+  limit: \"20\"",
    "   color: blue"
   ],
   "findings": [
    {
     "level": "warning",
     "code": "stale-config",
     "object": "Deployment/api",
     "namespace": "default",
     "message": "ConfigMap/api changes, but the pods do not restart and keep the old values",
     "fix": "Add a hash of it to the pod annotations."
    }
   ]
  },
  "how": "Put a hash of the config in the pod annotations. The pods then restart when it changes.",
  "fixed": {
   "diff": [
    " ...",
    "       labels:",
    "         app: api",
    "+      annotations:",
    "+        checksum/config: 5f1c9e",
    "     spec:",
    "       containers:",
    " ...",
    "   name: api",
    " data:",
    "-  limit: \"10\"",
    "+  limit: \"20\"",
    "   color: blue"
   ],
   "findings": [
    {
     "level": "info",
     "code": "restart",
     "object": "Deployment/api",
     "namespace": "default",
     "message": "pods restart (labels and annotations only): metadata.annotations",
     "fix": ""
    }
   ]
  }
 },
 {
  "title": "Clean up config",
  "why": "A container still reads the removed key.",
  "risky": {
   "diff": [
    " ...",
    "   name: api",
    " data:",
    "-  limit: \"10\"",
    "   color: blue"
   ],
   "findings": [
    {
     "level": "error",
     "code": "missing",
     "object": "Deployment/api",
     "namespace": "default",
     "message": "new pods can not start: key limit is removed from ConfigMap/api, but still used",
     "fix": ""
    },
    {
     "level": "warning",
     "code": "stale-config",
     "object": "Deployment/api",
     "namespace": "default",
     "message": "ConfigMap/api changes, but the pods do not restart and keep the old values",
     "fix": "Add a hash of it to the pod annotations."
    }
   ]
  },
  "how": "Remove the variable that uses it as well.",
  "fixed": {
   "diff": [
    " ...",
    "         ports:",
    "         - containerPort: 8080",
    "-        env:",
    "-        - name: LIMIT",
    "-          valueFrom:",
    "-            configMapKeyRef:",
    "-              name: api",
    "-              key: limit",
    " ---",
    " apiVersion: v1",
    " ...",
    "   name: api",
    " data:",
    "-  limit: \"10\"",
    "   color: blue"
   ],
   "findings": [
    {
     "level": "info",
     "code": "restart",
     "object": "Deployment/api",
     "namespace": "default",
     "message": "pods restart: spec.containers[api].env",
     "fix": ""
    }
   ]
  }
 }
];

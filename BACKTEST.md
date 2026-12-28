# Tried on upgrades that failed for real users

15 failed Helm upgrades from public issues, rendered with the versions from the report, or the nearest ones that
show the change, and compared with `manifestproof diff`. All of them are reports of a field that Kubernetes does not let
you change, so this says nothing about the traffic and data checks.

| Chart | Upgrade | Report | What manifestproof says |
| --- | --- | --- | --- |
| tempo-distributed | 2.10.0 to 2.19.0 | [grafana-community/helm-charts#472](https://github.com/grafana-community/helm-charts/issues/472) | `Service/r-tempo-memcached`: clusterIP can not change to None |
| volcano | 1.8.2 to 1.9.0 | [volcano-sh/volcano#3496](https://github.com/volcano-sh/volcano/issues/3496) | `Job/r-admission-init`: template.spec.containers[main].image, template.spec.containers[main].imagePullPolicy can not change |
| aws-node-termination-handler | 0.15.0 to 0.15.1 | [aws/eks-charts#546](https://github.com/aws/eks-charts/issues/546) | `RoleBinding/r-aws-node-termination-handler-psp`: roleRef.kind can not change |
| kured | 2.17.0 to 3.0.0 | [kubereboot/kured#610](https://github.com/kubereboot/kured/issues/610) | `DaemonSet/r-kured`: selector.matchLabels.app, selector.matchLabels.app.kubernetes.io/instance, selector.matchLabels.app.kubernetes.io/name, selector.matchLabels.release can not change |
| cloudflare-tunnel-ingress-controller | 0.0.18 to 0.0.23 | [STRRL/cloudflare-tunnel-ingress-controller#308](https://github.com/STRRL/cloudflare-tunnel-ingress-controller/issues/308) | `RoleBinding/r-cloudflare-tunnel-ingress-controller-controlled-cloudflared-connector`: roleRef.kind can not change |
| system-upgrade-controller | 0.3.1 to 0.4.0 | [nimbolus/helm-charts#17](https://github.com/nimbolus/helm-charts/issues/17) | `ClusterRoleBinding/system-upgrade`: roleRef.name can not change |
| ambassador | 6.5.2 to 6.7.1 | [emissary-ingress/emissary#3363](https://github.com/emissary-ingress/emissary/issues/3363) | `RoleBinding/r-ambassador`: roleRef.name can not change |
| vault | 0.9.1 to 0.16.1 | [hashicorp/vault-helm#658](https://github.com/hashicorp/vault-helm/issues/658) | **not reproduced**, see below |
| nri-metadata-injection | 1.3.0 to 1.3.2 | [newrelic/helm-charts#248](https://github.com/newrelic/helm-charts/issues/248) | `Job/r-nri-metadata-injection-job`: template.metadata.labels.app.kubernetes.io/version, template.metadata.labels.helm.sh/chart and more can not change |
| openfga | 0.1.22 to 0.1.23 | [openfga/helm-charts#69](https://github.com/openfga/helm-charts/issues/69) | `Job/r-openfga-migrate`: template.spec.containers[migrate-database].image can not change |
| airflow | 1.6.0 to 1.7.0 | [apache/airflow#27561](https://github.com/apache/airflow/issues/27561) | `Job/r-create-user`: template.spec.containers[create-user].env[AIRFLOW__CELERY__CELERY_RESULT_BACKEND], template.spec.containers[create-user].env[AIRFLOW__CELERY__RESULT_BACKEND] and more can not change |
| mailu | 2.5.1 to 2.6.0 | [Mailu/helm-charts#513](https://github.com/Mailu/helm-charts/issues/513) | `StatefulSet/r-mailu-clamav`: volumeClaimTemplates[data].metadata.labels.helm.sh/chart can not change |
| weblate | 0.4.15 to 0.4.18 | [WeblateOrg/helm#226](https://github.com/WeblateOrg/helm/issues/226) | `StatefulSet/r-postgresql`: selector.matchLabels.app.kubernetes.io/component, selector.matchLabels.role and more can not change |
| garage | 0.7.1, other values | [datahub-local/garage-helm#44](https://github.com/datahub-local/garage-helm/issues/44) | **not reproduced**, see below |
| kiali-server | 1.67.0, other values | [kiali/kiali#6139](https://github.com/kiali/kiali/issues/6139) | `ClusterRoleBinding/kiali`: roleRef.name can not change |

- It names the object of the report in 13 of 15. In the other two, vault and garage, the old and the new StatefulSet have
  the same fixed fields in the versions I rendered, and a real API server accepts them, so I could not reproduce them.
- Against a k3s 1.34.2 API server, tool and server gave the same answer for all 242 changed objects that could be tried.
  The server confirmed 12 of the 13. The ambassador RoleBinding uses an API version that 1.34 no longer has.
- 10 upgrades of the same charts that nobody reported served as controls. 9 have no error. The tenth, volcano 1.8.1 to
  1.8.2, has one for `Job/r-admission-init`, and the server really refuses that change.

# Dragonfly certificate admission

The existing Dragonfly ACL ResourceSet and application account names remain
unchanged. The RGD also manages the existing `dragonfly-<app>` ACL input
provider in the `database` namespace, replacing the nested Flux
Kustomization. The `DATABASE_OWNER` override continues to specify the ACL
user; the certificate identity is unchanged. Before removing existing nested
Kustomizations, protect the live ACL input providers from Flux pruning so
KRO can adopt them without interrupting the ACL ResourceSet.

The default `components/dragonfly` component declares a
`DragonflyClient` and labels Pod templates; admission injects the tunnel
(native init sidecar) and its CSI volume. `dragonfly/noproxy` declares a
direct client; the certificate is mounted only
in `DRAGONFLY_CONTAINER` (app by default). Manual consumers supply an
explicit `dragonfly.naktis.eu/client` Pod label. Set
`DRAGONFLY_SERVICE_ACCOUNT` only if the chart-generated SA is not APP.

The existing `dfguard-client-ca` ClusterIssuer requires approver-policy and
each declared ServiceAccount is bound to the exact DNS SAN identifying its
application. Workload requests for either database use the shared
`csi.cert-manager.io` driver with token requests; the independent PostgreSQL
driver is removed. Existing PostgreSQL and Dragonfly client CA keys are
unchanged. DFGuard's existing `database-server-ca` and
`dragonfly-client-ca` namespaced issuers continue using the default approver.
The DFGuard chart's service account is granted CSR creation and restricted to
these local issuers.

Renovate uses its dedicated job ServiceAccount and an operator-identity-scoped
Job policy to label the job's Pod template. Forgejo, Infisical and LiteLLM
label their existing workload identities and no longer inject certificates
independently. Immich's server uses its server SA and the ML selector remains
excluded. Paperless uses direct TLS; Firefly's data importer is excluded.

## Rollout

Verify actual chart-rendered ServiceAccount names, KRO-generated resources,
admission CEL typechecking and CSI registration against the cluster before
merging. Ensure all per-app policies and infrastructure RBAC exist before
restarting Pods. The existing driver's switch to token requests affects
renewal of existing mounts; coordinate the cutover. Verify that each app
can authenticate only as its own DNS SAN and that unauthorized DNS SANs,
wildcards, other issuers and default ServiceAccounts are denied. Verify
DFGuard's upstream and server certificates renew with the local issuers.
Check direct Paperless and operator-generated Renovate/LiteLLM workloads.
Existing certificates remain valid until expiry or CA rotation.

The inactive Nitter manifest currently renders a searxng-named HelmRelease; correct that pre-existing mismatch before enabling Nitter.

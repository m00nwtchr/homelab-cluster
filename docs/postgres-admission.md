# PostgreSQL certificate admission migration

This is a staged rollout, not a completed security cutover. Atuin is the first
consumer. The legacy `components/database` and `components/database/manual`
stay available until the remaining consumers have been migrated. Dragonfly's
CSI driver, issuer and Kustomize components are unchanged.

## Usage

For an app-template HelmRelease containing **one Deployment or StatefulSet and
one PostgreSQL client container**, replace `components/database` with
`components/database/admission` in the Flux Kustomization and depend on
`kro-system/kro-config`. The component provisions the same PostgresDatabase,
sets the workload's selection label, references the existing app-template
ServiceAccount (normally the Helm release name), and retains the scheduling gates.
It neither creates a ServiceAccount nor overrides one on the Pod. It does not configure any TLS volume itself.

```yaml
components:
  - ../../../../components/database/admission
dependsOn:
  - name: kro-config
    namespace: kro-system
postBuild:
  substitute:
    APP: example
    DATABASE_CONTAINER: app # optional; defaults to app
    DATABASE_SERVICE_ACCOUNT: example # optional; defaults to APP
    DATABASE_MODE: transaction # optional; transaction, session, direct
    DATABASE_HOST: "" # optional explicit override
```

This helper sets the label through app-template defaultPodOptions. Do not use
it for a chart with multiple unrelated controllers or controller-specific label
overrides without reviewing the final render. Existing ServiceAccounts and
post-renderers are left intact. Set DATABASE_SERVICE_ACCOUNT if the rendered
ServiceAccount name differs from APP; the namespace default account is prohibited. Use the manual component and declare `clients` explicitly instead:

```yaml
apiVersion: kro.run/v1alpha1
kind: PostgresDatabase
metadata:
  name: example
  namespace: default
spec:
  accounts:
    - name: worker
      connectionLimit: 5
    - name: reader
  permissions:
    connect:
      - name: example-worker
      - name: example-reader
      - name: grafana-read # external role: granted, not created
      - name: PUBLIC
        type: revoke
  schemas:
    - name: public
      permissions:
        usage:
          - name: example-worker
          - name: example-reader
  clients:
    - name: api
      serviceAccount: example
      containers:
        - name: app
          accounts: [owner, reader]
    - name: worker
      serviceAccount: example-worker
      containers:
        - name: migrate
          init: true
          accounts: [worker]
        - name: worker
          accounts: [worker]
```

The API pod uses labels `postgres.naktis.eu/database: example` and
`postgres.naktis.eu/client: api` and its existing ServiceAccount `example`.
The worker uses the same database label, client label `worker`, and its
existing ServiceAccount `example-worker`. The client label defaults to
`app` when omitted, as in the standard component. Set labels on the intended
Pod template, not only on the Deployment metadata. Multiple client definitions
may use the same existing ServiceAccount, but that identity then has certificate
approval permissions for the union of their accounts; labels only scope mount
injection. Use distinct workload identities if issuance permissions must differ. No other pod or sidecar should get a client key.
The alias `owner` is reserved for the database owner. The other aliases refer
to RGD-created roles named `<database>-<account>`. Grants can refer to any
existing PostgreSQL role, but grants alone do not authorize certificate issuance.

| Account | Secret | Certificate directory |
| --- | --- | --- |
| owner | example-postgres | /var/run/secrets/postgresql |
| worker | example-postgres-worker | /var/run/secrets/postgresql-worker |
| reader | example-postgres-reader | /var/run/secrets/postgresql-reader |

Each URL uses `sslmode=verify-full` and the existing root CA path.
`host` overrides `mode`; otherwise transaction uses `pooler-rw.postgres.svc`,
session uses `pooler-rw-se.postgres.svc`, direct uses `postgres-rw.postgres.svc`.
Existing applications with manual connection strings can retain those strings.
SQL object grants (tables, sequences, functions, default privileges) are not
implied by CONNECT or schema USAGE.

## Security model

- One separate CSI driver, `postgres.csi.cert-manager.io`, has
  `useTokenRequest: true`, separate host socket/data paths, and no dependency on
  changing the existing driver.
- The per-database MAP/VAP bindings select only the database label in its own
  namespace and use the PostgresDatabase as parameters. Mutation resolves only
  the selected client and configured existing ServiceAccount, targets exact main/init container names,
  preserves existing mounts and volumes, and refuses conflicting certificate
  volumes or extra key mounts. Existing CA volumes may be shared by Dragonfly.
- Kro creates namespaced CSR-create bindings, exact-CN
  CertificateRequestPolicies and policy-use bindings for existing workload
  ServiceAccounts. Issuance policy allows client auth, no CA issuance, a 24h
  maximum, and no SANs. The per-database request admission binding limits
  the declared identities to the workload issuer in their own namespace; the
  CSR-create binding depends on the issuer binding. No blanket CSR-create
  grant is given to all service accounts. Check whether an existing identity
  legitimately requests certificates from other issuers before opting it in.
- Per-client identities are per **pod**, not per container: containers within
  one pod are not a strong security boundary. Do not give untrusted principals
  Pod/Deployment creation in namespaces where they can select these accounts,
  permission to token-request/impersonate these accounts, write PostgresDatabase
  CRs, write approval bindings, or access the CA key. The generated CR is an
  administrator-controlled GitOps API, not a self-service tenant API.
- Database and role names are global to this shared PostgreSQL cluster; keep
  them unique across namespaces. Never assign one database's owner to an
  unrelated instance. Additional role deletion may require revoking dependent
  privileges first.
- **The existing CA is shared by the old and new issuer during rollout.**
  The old driver and old issuer remain a bypass for actors with sufficient
  workload/CSR rights. The new issuer's approval is constrained, but this is
  not a secure cutover until the legacy issuer is retired, existing legacy
  credentials have expired or the client CA is rotated, and workload/RBAC
  restrictions are verified. No SPIFFE assumptions are made.

## Rollout and validation (required before expanding)

1. Verify CNPG's installed Database and DatabaseRole CRDs include
   permissions, schemas, password.mode and reclaim policy. Verify kro's
   DeletionPolicy feature gate, and the MAP v1beta1 API. Take a database backup.
   Validate the existing database and owner names, resource ownership, and
   retained policies on live objects; do not delete/recreate an RGD or CR.
2. Inventory **live** ClusterIssuers against the cert-manager Helm
   `approveSignerNames` allowlist. It must include existing non-Postgres signers
   and the legacy Postgres signer, not `postgres-workload-ca`. Verify auto-
   approval RBAC is effective before accepting any secure workload. If your
   cluster differs from Git, adjust the allowlist first. Do not disable all
   automatic approval without replacing the other issuance policies.
3. Reconcile cert-manager, approver-policy, postgres-csi-driver, then kro-config.
   Check both DaemonSets are Ready on each node and their socket/data paths do
   not overlap. Check the RGD Ready condition and existing owner/database UIDs.
   Confirm the actual owner/db objects have retain and Orphaned policies.
   The RGD follows the latest supplied database definition: the owner and
   additional connection Secrets are one `connection` collection. On the first
   reconcile from the old singleton definition, verify the existing owner
   Secret remains available (and its URL unchanged); check the collection
   adoption/garbage-collection behavior before rolling workloads. Confirm
   `stringData` reconciles correctly with kro's server-side apply. The RGD
   itself retains Flux prune protection; the retained Database and owner
   DatabaseRole use kro Orphaned plus CNPG retain, without child Flux prune
   annotations.
4. Reconcile only the Atuin pilot. Check the PostgresDatabase, the chart's
   existing ServiceAccount, generated policy, RoleBinding, ClusterRoleBinding,
   and the mount mutation, mount validation and issuer validation bindings. Inspect the admission policy's status.typeChecking warnings.
   Use `kubectl apply --dry-run=server -o yaml -f pod.yaml` on a test Pod with
   the Atuin identity and expected app container before rollout. It should
   have one `pg-client-owner` CSI volume and one root-ca volume, both mounted
   only in app; add a harmless sidecar and confirm it gets neither key mount.
   Dry-run an unrecognized account/container and wrong ServiceAccount; these
   must be denied. A hand-written volume with another common-name, issuer or
   key path must also fail.
5. Check the actual CertificateRequest is created as
   `system:serviceaccount:default:atuin`, with the exact
   expected CN and Approved only by approver-policy. In an isolated test
   namespace, verify a wrong CN, excessive duration, SAN, CA request and
   non-Postgres issuer are not issued. Confirm the application connects using
   TLS and renews after rotation. Confirm legacy and Dragonfly renewals
   continue. Admission rejection or Pending/Denied requests mean stop and
   diagnose; don't relax policy to get a green deployment.
6. Migrate remaining workloads, one group at a time; confirm all old volumes
   and static client cert consumers are gone. Use exact controller and
   container selection for multi-controller charts.
7. Only then remove `postgres-client-ca` from the default approver's signer
   allowlist and remove the **legacy ClusterIssuer resource** (not the CA
   Certificate/Secret referenced by the replacement). Verify that no issuer
   accepts the old requests, that no old CertificateRequests can be approved,
   and rotate the CA / wait out existing certificates as appropriate to the
   desired trust boundary. Re-evaluate the issuer alias and old driver usage
   before declaring the migration complete.

### Remaining inventory

| Group | Consumers / considerations |
| --- | --- |
| Standard app-template | Attic, Mealie, Miniflux, Ntfy, Vaultwarden, Vikunja, Home Assistant (owner hass), Blocky, GoToSocial, Mautrix Meta, Autobrr, Bazarr, Lidarr, Prowlarr, Radarr, Seerr, Sonarr, Memini. Check app/main, custom pooler URLs, existing service accounts, RBAC and post-renderers. |
| Multiple containers/controllers | Honcho (server + deriver), Dawarich (app + Sidekiq), Paperless (not Gotenberg), Immich (server only; not ML). Explicitly map targets. Preserve unrelated CA/Dragonfly mounts. |
| Nonstandard charts/operator | Forgejo and Infisical use manual mounts; remove PostgreSQL mount wiring but keep shared root CA for Dragonfly where needed. LiteLLM has an operator-created Pod, static client cert and a Redis MAP that expects a root CA volume; explicitly handle operator ServiceAccount and remove the static issuer path. |
| Cross-namespace | Grafana's grafana-read client is external to the database RGDs. Add explicit approval and mount authorization in Grafana's namespace, not an unrestricted cross-namespace permission. |
| Disabled/commented | Open WebUI, n8n, Baikal, Firefly, FreshRSS, SFTPGo, Apoci, Maubot, Mautrix Discord, Dispatcharr, Trek, Dashbrr, RSSFlow; update before re-enabling. Pinepods references a separate database/pass component. |

Rollback of the pilot: restore its previous Flux component and original
workload selection, keeping the legacy issuer available. Do not delete the
PostgresDatabase or alter the database/role reclaim settings. The old and new
drivers are deliberately independent for this staged rollback.

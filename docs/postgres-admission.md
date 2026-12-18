# PostgreSQL certificate admission cutover

One coordinated migration of the PostgreSQL consumers, retaining the existing
`postgres-client-ca` ClusterIssuer, CA Secret, database and owner roles. PostgreSQL and Dragonfly share the original cert-manager CSI driver with
Kubernetes workload identity (token requests).

## Application configuration

Normal app-template consumers continue to include `components/database`.
The component provisions a PostgresDatabase, authorizes the existing application
ServiceAccount and labels its Pod template. No special PostgreSQL ServiceAccount
is created. The default container is `app`, the default role is `owner`.

| Flux substitution        | Default                                         |
| ------------------------ | ----------------------------------------------- |
| APP                      | Required, database and instance name            |
| DATABASE_OWNER           | APP                                             |
| DATABASE_EXTENSIONS      | []                                              |
| DATABASE_CONTAINER       | app                                             |
| DATABASE_SERVICE_ACCOUNT | APP                                             |
| DATABASE_MODE            | transaction (session and direct also supported) |
| DATABASE_HOST            | Empty (override the mode-derived host)          |

Use `components/database/admission/manual` for charts or operators whose Pod
templates need to be labeled individually. Label only the Pods that use the
database with `postgres.naktis.eu/database: <instance>` and
`postgres.naktis.eu/client: <client>`. The original `database/manual` only
provisions the DB and does not authorize or mutate Pods.

Example for an explicit multi-account client (SQL grants are independent from
certificate authorization):

```yaml
apiVersion: kro.run/v1alpha1
kind: PostgresDatabase
metadata:
    name: example
    namespace: default
spec:
    accounts:
        - name: worker
    permissions:
        connect:
            - name: example-worker
            - name: existing-reader
    externalAccounts:
        - existing-reader
    clients:
        - name: app
          serviceAccount: example
          containers:
              - name: app
                accounts: [owner]
              - name: worker
                accounts: [worker]
        - name: reader
          namespace: observability
          serviceAccount: example-reader
          containers:
              - name: reader
                accounts: [existing-reader]
```

The owner mounts at /var/run/secrets/postgresql; other aliases mount at
/var/run/secrets/postgresql-ALIAS. The shared CA is at
/var/run/secrets/root-ca/ca.crt. Connection Secret names and URLs remain
defined by the original RGD. External accounts are literal existing SQL role
names; this does not create, drop or implicitly grant permissions to them.
A client with init containers may declare `init: true`.

The RGD binds exact common-name approval policies to the declared ServiceAccounts.
A service account is the security principal; anyone authorized to run a Pod as
that identity has its database permissions. Restrict Pod creation, use of these
ServiceAccounts, PostgresDatabase writes, admission policies, and RBAC writes to
trusted actors. Mounts restrict accidental exposure to other containers, not
compromised privileged Pods. The approval policies reject undesired subject
fields, CA certificates and excessive lifetimes. New workload certificates are
limited to 24h. The existing replication and pooler Certificates retain their
existing names, CNs, Secret references and renewal durations through
the default cert-manager approver via a namespaced `Issuer/postgres-client-ca`
in `postgres`. Both issuers share the same existing CA keypair, which is
already reflected into the PostgreSQL namespace. The workload `ClusterIssuer`
remains exclusive to approver-policy.

The `postgres` namespace is privileged: the default approver will approve
requests for its namespaced Issuer, so restrict creation of Certificates and
CertificateRequests, access to the CA Secret, and Pod creation in that namespace
to trusted infrastructure identities. Namespace scoping is not a separate CA
or a restriction on certificate subjects.

## Migration inventory

- Standard: Attic, Atuin, Mealie, Miniflux, Ntfy, Vaultwarden, Vikunja,
  Home Assistant (hass owner), Blocky, GoToSocial, Mautrix Meta, Autobrr,
  Bazarr, Lidarr, Prowlarr, Radarr, Seerr, Sonarr, Memini.
- Multi-container/controller: Honcho server + deriver, Dawarich app + sidekick,
  Paperless app only, Immich server only (not machine learning).
- Forgejo: main + configure-gitea init; chart-owned application SA.
- Infisical: chart-owned application SA and actual DB container.
- Grafana: Blocky's explicit cross-namespace client, existing grafana-read role.
- LiteLLM: explicit operator application SA; a native sidecar converts renewable
  CSI PEM material to the existing password-protected modern PKCS#12 format
  required by Prisma, publishing into a memory volume. The main container
  retains its existing paths. The old static Certificate is removed.
- Inactive manifests prepared without enabling them: Open WebUI, n8n, Baikal
  (PHP only), Firefly (core only), FreshRSS, SFTPGo, Apoci, Maubot,
  Mautrix Discord, Dispatcharr. Commented Trek, Dashbrr and RSSFlow remain
  commented; review if re-enabled. Inactive Pinepods references a separate
  database/pass path, not this certificate component.

## Before reconciliation

This is a coordinated Git change, not an atomic Kubernetes operation. Existing
Pods keep their existing mounts until replaced; legacy requests will no longer
be automatically approved after the cert-manager values change. Existing
issued certificates remain valid until expiry or CA rotation; reusing the CA
does not retroactively revoke them. A legacy Pod restarted during the cutover
may temporarily fail to mount. Schedule a maintenance window.

1. Inspect rendered chart/CRD versions and validate the MAP/VAP CEL using the
   actual API server; verify all generated ServiceAccount and container names,
   CSI socket/driver registration, KRO binding generation, and Flux patch
   order/substitution. Verify the app-template default SA, Immich server SA,
   Forgejo init name, and Grafana/LiteLLM operator-generated Pod templates.
2. Verify the reflected CA Secret in `postgres` and the namespaced
   `Issuer/postgres-client-ca` are ready. Verify the replication and pooler
   Certificates reference this Issuer. Inspect current cert expiry. Ensure the
   workload approver-policy controller and shared driver are ready before disabling
   default approval for the workload ClusterIssuer. Flux dependencies order
   application changes after the new approver and driver, but do not make the
   controller rollover and all Pod replacements atomic.
3. Verify issuance and renewal of both infrastructure Certificates through
   the default approver. Check that the default approver can approve
   `issuers.cert-manager.io/postgres.postgres-client-ca` but cannot approve
   `clusterissuers.cert-manager.io/postgres-client-ca`. Verify approver-policy
   has the inverse permission for these two signers.
4. Verify each PostgresDatabase is Ready with its exact CN approval roles and
   bindings. Replace all legacy client Pods, checking readiness, CSI volume
   attributes, actual container mount isolation and application connectivity.
   Explicitly test LiteLLM PKCS#12 conversion, startup and renewal.
5. Exercise negative tests: wrong account, wrong SA, wrong namespace, wrong
   signer, longer lifetime, legacy-driver request, and unlisted container.
   Audit for old Pods, outstanding requests, obsolete static client Secrets
   and unexpected certificate subjects. Rotate the CA separately if old
   certificates must be invalidated before expiry.
6. Confirm Dragonfly and all other issuers work, including the namespaced DFGuard infrastructure certificates. See [Dragonfly admission](dragonfly-admission.md).

Rollback must restore the former application wiring and the legacy default
approval for the PostgreSQL ClusterIssuer together (temporarily reopening the old
trust boundary). Never delete PostgresDatabase instances as a rollback.
Keep historical Flux ownership/pruning protections until resource ownership
has been independently verified. Database and owner retain/Orphaned semantics
and the additional role delete policy are unchanged.

Static checks: `python tests/postgres-admission/test_manifests.py`. They
validate manifests, identity wiring, component structure and compile the
PKCS#12 helper; they do not prove live CEL compilation, chart rendering,
certificate issuance, operator behavior or workload connectivity.

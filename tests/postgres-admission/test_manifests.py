"""Static regression checks; live API, CEL typechecking and issuance tests remain required."""
from pathlib import Path
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[2]

def docs(path):
    return list(yaml.safe_load_all((ROOT / path).read_text()))

def one(path, kind, name):
    return next(d for d in docs(path) if d["kind"] == kind and d["metadata"]["name"] == name)

KRO = "kubernetes/apps/kro-system/kro/config/"
CM = "kubernetes/apps/cert-manager/cert-manager/"

class PostgresAdmission(unittest.TestCase):
    def test_rgds_preserve_existing_resources(self):
        rgd = one(KRO + "postgresdatabase-rgd.yaml", "ResourceGraphDefinition", "postgresdatabase")
        resources = {r["id"]: r["template"] for r in rgd["spec"]["resources"]}
        self.assertEqual(resources["connection"]["metadata"]["name"], "${schema.metadata.name}-postgres")
        self.assertNotIn("annotations", resources["connection"]["metadata"])
        self.assertEqual(resources["database"]["spec"]["databaseReclaimPolicy"], "retain")
        self.assertEqual(resources["role"]["spec"]["databaseRoleReclaimPolicy"], "retain")
        self.assertEqual(resources["database"]["metadata"]["annotations"]["kro.run/deletion-policy"], "Orphaned")
        self.assertEqual(resources["approvalPolicies"]["spec"]["allowed"]["usages"], ["client auth"])
        self.assertTrue(resources["approvalPolicies"]["spec"]["allowed"]["commonName"]["required"])
        self.assertFalse(resources["approvalPolicies"]["spec"]["allowed"]["isCA"])
        self.assertEqual(resources["approvalPolicies"]["spec"]["selector"]["issuerRef"]["name"], "postgres-workload-ca")
        self.assertEqual(resources["approvalRoles"]["rules"][0]["verbs"], ["use"])
        self.assertEqual(resources["requestRoles"]["subjects"][0]["kind"], "ServiceAccount")
        for binding in ["mutationBinding", "validationBinding"]:
            spec = resources[binding]["spec"]
            self.assertEqual(spec["paramRef"]["parameterNotFoundAction"], "Deny")
            self.assertIn("postgres.naktis.eu/database", spec["matchResources"]["objectSelector"]["matchLabels"])

    def test_approval_is_disjoint(self):
        cm = one(CM + "app/helmrelease.yaml", "HelmRelease", "cert-manager")
        signers = cm["spec"]["values"]["approveSignerNames"]
        self.assertNotIn("clusterissuers.cert-manager.io/*", signers)
        self.assertNotIn("clusterissuers.cert-manager.io/postgres-workload-ca", signers)
        ap = one(CM + "approver-policy/helmrelease.yaml", "HelmRelease", "cert-manager-approver-policy")
        self.assertEqual(ap["spec"]["values"]["app"]["approveSignerNames"], ["clusterissuers.cert-manager.io/postgres-workload-ca"])
        csi = one(CM + "postgres-csi-driver/helmrelease.yaml", "HelmRelease", "postgres-csi-driver")
        driver = csi["spec"]["values"]["app"]["driver"]
        self.assertEqual(driver["name"], "postgres.csi.cert-manager.io")
        self.assertTrue(driver["useTokenRequest"])

    def test_admission_fail_closed(self):
        p = one(KRO + "postgres-client-admission.yaml", "MutatingAdmissionPolicy", "postgres-client-mounts")
        self.assertEqual(p["spec"]["failurePolicy"], "Fail")
        self.assertEqual(p["spec"]["reinvocationPolicy"], "IfNeeded")
        self.assertEqual(p["spec"]["paramKind"]["kind"], "PostgresDatabase")
        v = one(KRO + "postgres-client-admission.yaml", "ValidatingAdmissionPolicyBinding", "postgres-client-opt-in")
        self.assertEqual(v["spec"]["validationActions"], ["Deny"])
        r = one(KRO + "postgres-client-admission.yaml", "ClusterRole", "postgres-workload-request")
        self.assertEqual(r["rules"], [{"apiGroups": ["cert-manager.io"], "resources": ["certificaterequests"], "verbs": ["create"]}])

    def test_component_does_not_inject_certificates(self):
        component = docs("kubernetes/components/database/admission/kustomization.yaml")[0]
        self.assertIn("../manual", component["components"])
        for patch in component["patches"]:
            self.assertNotIn("postgres-certs", patch["patch"])
            self.assertNotIn("volumeAttributes", patch["patch"])
            yaml.safe_load(patch["patch"])

if __name__ == "__main__":
    unittest.main()

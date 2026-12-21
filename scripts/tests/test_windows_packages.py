"""Test installer authoring and detection without Windows or packaging tools."""

from pathlib import Path
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import package_windows as packages


class WindowsPackageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="windows packages ")
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.files = self.work / "files"
        for name in (packages.LAUNCHER, packages.BACKEND, "legacy.dll", "tdm/licenses/TDM & dependencies.txt",
                     "de/Forms.resources.dll", "fr/Forms.resources.dll"):
            path = self.files / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture")

    def source(self, version):
        packages.installer_source(self.work, version)
        return ET.parse(self.work / "installer.wxs").find("{*}Product")

    def test_machine_install_includes_all_files_and_one_shortcut(self):
        product = self.source("1.0.0")
        self.assertEqual(product.find("{*}Package").get("InstallScope"), "perMachine")
        install = product.find(".//{*}Directory[@Id='ProgramFiles64Folder']/{*}Directory[@Id='INSTALLFOLDER']")
        components = install.findall(".//{*}Component")
        sources = [component.find("{*}File").get("Source") for component in components]
        self.assertCountEqual(sources, [p.relative_to(self.work).as_posix() for p in self.files.rglob("*") if p.is_file()])
        self.assertTrue(all(c.get("Win64") == "yes" for c in components))
        self.assertCountEqual([c.get("Id") for c in components],
                              [r.get("Id") for r in product.findall("{*}Feature/{*}ComponentRef")])
        shortcut, = product.findall(".//{*}Shortcut")
        self.assertEqual(shortcut.get("Directory"), "ProgramMenuFolder")

    def test_versioned_product_and_stable_component_identity(self):
        old = self.source("1.0.0")
        self.assertEqual(old.get("Id"), "86009B1E-0888-59A5-B7EE-6AEF0E64C92B")
        self.assertEqual(self.source("1.0.0").get("Id"), old.get("Id"))
        (self.files / "extra.dll").touch()
        new = self.source("1.1.0")
        self.assertNotEqual(old.get("Id"), new.get("Id"))
        self.assertEqual(old.get("UpgradeCode"), new.get("UpgradeCode"))
        self.assertTrue(new.find("{*}MajorUpgrade").get("DowngradeErrorMessage"))

        def identities(product):
            return {c.find("{*}File").get("Source"): c.get("Guid") for c in product.findall(".//{*}Component")}

        before, after = identities(old), identities(new)
        self.assertEqual(len(set(after.values())), len(after))
        self.assertLess(before.items(), after.items())

    def test_version_limits(self):
        packages.validate_version("255.255.65535")
        for version in ("256.0.0", "1.256.0", "1.0.65536", "0.1", "1.0.0.1", "01.0.0", "1.0.0-beta"):
            with self.subTest(version=version), self.assertRaises(ValueError):
                packages.validate_version(version)

    def test_intune_metadata_must_match_installer(self):
        product = self.source("1.0.0")
        package = self.work / "app.intunewin"
        msi = self.work / "app.msi"

        def write_package(setup, version, code):
            xml = (f"<ApplicationInfo><SetupFile>{setup}</SetupFile><MsiInfo>"
                   f"<MsiProductVersion>{version}</MsiProductVersion><MsiProductCode>{code}</MsiProductCode>"
                   "</MsiInfo></ApplicationInfo>")
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr("IntuneWinPackage/Metadata/Detection.xml", xml)
                archive.writestr("IntuneWinPackage/Contents/IntunePackage.intunewin", b"payload")

        write_package(msi.name, "1.0.0", product.get("Id"))
        packages.check_intune(package, msi, product)
        for args in (("wrong.msi", "1.0.0", product.get("Id")), (msi.name, "0.0.1", product.get("Id")),
                     (msi.name, "1.0.0", product.get("UpgradeCode"))):
            write_package(*args)
            with self.subTest(args=args), self.assertRaises(ValueError):
                packages.check_intune(package, msi, product)


if __name__ == "__main__":
    unittest.main()

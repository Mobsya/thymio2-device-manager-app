#!/usr/bin/env python3
"""Build a per-machine Windows x64 MSI and a Win32 Intune package containing it."""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile

from fetch_tdm import ROOT, digest, read_version

LAUNCHER = "thymio-2-device-manager.exe"
BACKEND = "thymio-device-manager.exe"
WIX = "http://schemas.microsoft.com/wix/2006/wi"


def validate_version(version):
    if not re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", version):
        raise ValueError(f"Expected major.minor.patch, got {version}")
    major, minor, patch = map(int, version.split("."))
    if major > 255 or minor > 255 or patch > 65535:
        raise ValueError(f"MSI version exceeds 255.255.65535: {version}")


def installer_source(work, version):
    """Harvest only the fresh publish directory, with stable component IDs across upgrades."""
    ET.register_namespace("", WIX)
    tree = ET.parse(ROOT / "win/installer.wxs")
    product = tree.find("{*}Product")
    family = uuid.UUID(product.get("UpgradeCode"))
    product.set("Version", version)
    product.set("Id", str(uuid.uuid5(family, version)).upper())
    feature = product.find("{*}Feature")
    files = work / "files"
    dirs = {files: product.find(".//{*}Directory[@Id='INSTALLFOLDER']")}
    for path in sorted(files.rglob("*")):
        if path == files / LAUNCHER:
            continue
        relative = path.relative_to(files).as_posix()
        guid = uuid.uuid5(family, relative.casefold())
        parent = dirs[path.parent]
        if path.is_dir():
            dirs[path] = ET.SubElement(parent, "Directory", Id="D" + guid.hex, Name=path.name)
        else:
            component = ET.SubElement(parent, "Component", Id="C" + guid.hex,
                                      Guid=str(guid).upper(), Win64="yes")
            ET.SubElement(component, "File", Id="F" + guid.hex, Source="files/" + relative, KeyPath="yes")
            ET.SubElement(feature, "ComponentRef", Id=component.get("Id"))
    ET.indent(tree)
    tree.write(work / "installer.wxs", encoding="utf-8", xml_declaration=True)
    return product


def compile_msi(work, msi):
    if os.name == "nt":
        wix = Path(os.environ["WIX"]) / "bin" if "WIX" in os.environ else Path(".")
        subprocess.run([wix / "candle.exe", "-nologo", "-arch", "x64", "installer.wxs"], cwd=work, check=True)
        subprocess.run([wix / "light.exe", "-nologo", "-out", msi, "-spdb", "installer.wixobj"],
                       cwd=work, check=True)
    else:
        subprocess.run(["wixl", "-a", "x64", "-o", msi, "installer.wxs"], cwd=work, check=True)


def check_intune(package, msi, product):
    with zipfile.ZipFile(package) as archive:
        info = ET.fromstring(archive.read("IntuneWinPackage/Metadata/Detection.xml"))
        content = archive.getinfo("IntuneWinPackage/Contents/IntunePackage.intunewin")
        if not content.file_size or archive.testzip() is not None:
            raise ValueError("Damaged Intune package")
    if (info.findtext("SetupFile") != msi.name
            or info.findtext("MsiInfo/MsiProductVersion") != product.get("Version")
            or uuid.UUID(info.findtext("MsiInfo/MsiProductCode", "")) != uuid.UUID(product.get("Id"))):
        raise ValueError("Intune detection metadata does not match the MSI")


def build_intune(msi, product, tool):
    output = msi.parent.parent / "intune"
    output.mkdir()
    package = output / (msi.stem + ".intunewin")
    if os.name == "nt":
        subprocess.run([tool, "-c", msi.parent, "-s", msi, "-o", output, "-q"], check=True)
    else:
        summary = subprocess.check_output(["msiinfo", "suminfo", msi], text=True,
                                          env=dict(os.environ, LC_ALL="C"))
        package_code = re.search(r"Revision number \(UUID\): (\{[0-9A-Fa-f-]+\})", summary)
        if not package_code:
            raise ValueError("Missing MSI package code")
        subprocess.run(["dotnet", "run", "--file", ROOT / "scripts/pack_intune.cs", "--",
                        msi, output, product.get("Name"), product.get("Manufacturer"),
                        product.get("Version"), "{" + product.get("Id") + "}",
                        "{" + product.get("UpgradeCode") + "}", package_code[1]], check=True)
    check_intune(package, msi, product)
    return package


def publish(work, version, backend, metadata):
    files = work / "files"
    command = ["dotnet", "publish", ROOT / "win/thymio-2-device-manager.csproj",
               "-c", "Release", "-r", "win-x64", "--self-contained", "true",
               "-p:PublishSingleFile=false", "-p:DebugType=embedded",
               f"-p:AppVersion={version}", f"-p:TdmExecutable={backend}", "-o", files]
    if metadata:
        command.append(f"-p:TdmMetadataDir={metadata}")
    subprocess.run(command, check=True)
    expected = [(backend, files / BACKEND)]
    expected.extend((dll, files / dll.name) for dll in backend.parent.glob("*.dll"))
    if metadata:
        expected.extend((f, files / "tdm" / f.relative_to(metadata)) for f in metadata.rglob("*") if f.is_file())
    for source, target in expected:
        if digest(source) != digest(target):
            raise ValueError(f"Published file does not match {source}")
    for name in (LAUNCHER, "coreclr.dll", "System.Windows.Forms.dll"):
        if not (files / name).is_file():
            raise ValueError(f"Missing self-contained application file: {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", type=Path, default=ROOT / "win" / BACKEND)
    parser.add_argument("--metadata", type=Path)
    parser.add_argument("--version", help="Override VERSION.txt for local builds")
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    parser.add_argument("--msi-only", action="store_true")
    parser.add_argument("--intune-tool", default="IntuneWinAppUtil.exe")
    args = parser.parse_args()
    version = args.version or read_version(ROOT / "VERSION.txt")
    validate_version(version)
    stem = f"thymio-2-device-manager-{version}-windows-x64"
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="thymio-msi-") as temporary:
        work = Path(temporary)
        publish(work, version, args.backend.resolve(), args.metadata.resolve() if args.metadata else None)
        product = installer_source(work, version)
        # Content Prep packages everything in the source directory, including subdirectories.
        msi = work / "setup" / (stem + ".msi")
        msi.parent.mkdir()
        compile_msi(work, msi)
        if not args.msi_only:
            intune = build_intune(msi, product, args.intune_tool)
            shutil.copyfile(intune, output / intune.name)
            print(output / intune.name)
        shutil.copyfile(msi, output / msi.name)
        print(output / msi.name)
        print("MSI ProductCode {" + product.get("Id") + "}")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError, zipfile.BadZipFile) as error:
        sys.exit(str(error))

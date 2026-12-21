// Linux cross-build helper. Windows releases use Microsoft's IntuneWinAppUtil.
#:package SvRooij.ContentPrep@0.4.2
#:property PublishAot=false
using Microsoft.Extensions.Logging.Abstractions;
using System.Security.Cryptography;
using SvRooij.ContentPrep;
using SvRooij.ContentPrep.Models;

var msi = new FileInfo(args[0]);
var packager = new Packager(NullLogger<Packager>.Instance);
await packager.CreatePackage(msi.DirectoryName!, msi.FullName, args[1], new ApplicationDetails
{
    Name = args[2],
    SetupFile = msi.Name,
    MsiInfo = new MsiInfo
    {
        MsiPublisher = args[3],
        MsiProductVersion = args[4],
        MsiProductCode = args[5],
        MsiUpgradeCode = args[6],
        MsiPackageCode = args[7],
        MsiExecutionContext = SvRooij.ContentPrep.Models.ExecutionContext.System,
        MsiIsMachineInstall = true,
        MsiContainsSystemFolders = true,
    },
});

// Exercise the portal package and compare the recovered installer to the input.
var check = Directory.CreateDirectory(Path.Combine(args[1], "unpacked"));
await packager.Unpack(Path.Combine(args[1], Path.ChangeExtension(msi.Name, ".intunewin")), check.FullName);
using var original = msi.OpenRead();
using var recovered = File.OpenRead(Path.Combine(check.FullName, msi.Name));
if (!SHA256.HashData(original).SequenceEqual(SHA256.HashData(recovered)))
    throw new InvalidDataException("Intune package contained a different MSI.");

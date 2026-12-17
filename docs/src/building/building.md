# Building the Firmware

Steps to set up your environment, compile, and run `QemuQ35Pkg` and `QemuArmVirtPkg`.

## Developer Environment

This is a Stuart-based platform, so the default environment requirements come from the
[How to Build with Stuart](https://github.com/tianocore/tianocore.github.io/wiki/How-to-Build-With-Stuart)
instructions.

QEMU is used to run the locally compiled firmware on a virtual platform.

- **Windows:** No action is needed. An [external dependency](https://www.tianocore.org/edk2-pytool-extensions/features/extdep/)
  in the repository provides the necessary QEMU binaries.
- **Linux:** [Install QEMU](https://www.qemu.org/download/#linux).

This build uses [edk2-pytools](https://github.com/tianocore/edk2-pytool-extensions/tree/master/docs) for its
functionality. On most Linux distros, mono and nuget support require an extra step. See:
[A note on nuget on Linux](https://github.com/tianocore/edk2-pytool-extensions/blob/master/docs/usability/using_extdep.md#a-note-on-nuget-on-linux).

## CLANGPDB Toolchain

Both `QemuQ35Pkg` and `QemuArmVirtPkg` use the CLANGPDB toolchain exclusively. This enables development of both
architectures on Linux and Windows, native PE/COFF image generation, and PDBs that work with the
[uefi_debug_tools](https://github.com/microsoft/uefi_debug_tools) WinDbg infrastructure or
[lldb](https://lldb.llvm.org/).

LLVM version 21 or greater is recommended for use with EDK II and related projects. It can be downloaded from
[LLVM itself](https://github.com/llvm/llvm-project/releases). Add the directory containing the `clang` executable to
your `PATH` (restarting the terminal if necessary) and follow the steps below to build with Stuart.

```admonish note title="Hafnium and TF-A"
By default, Hafnium and TF-A (used in the `QemuArmVirtPkg` build) are pulled in as precompiled binaries. Passing
`HAF_TFA_BUILD=TRUE` on the `stuart_build` command line recompiles these components. This is only supported on Linux
as those projects do not build natively on Windows. They still use clang to compile.

Stuart setup checks out Hafnium and TF-A without recursively downloading their nested submodules. Source builds
only initialize Hafnium's `prebuilts`, `project/reference`, `third_party/dtc`, `third_party/googletest`, and
TF-A's `contrib/libtl`. At this time, Shrinkwrap, Event Log, libTPM, and Mbed TLS are not initialized.
```

## Building with Pytools

1. **\[Optional\] Create a Python virtual environment.** Generally once per workspace.

    ```bash
    python -m venv <name of virtual environment>
    ```

2. **\[Optional\] Activate the virtual environment.** Each time a new shell is opened.

    - Linux

      ```bash
      source <name of virtual environment>/bin/activate
      ```

    - Windows

      ```bash
      <name of virtual environment>/Scripts/activate.bat
      ```

3. **Install Pytools.** Generally once per virtual env or whenever `pip-requirements.txt` changes.

    ```bash
    pip install --upgrade -r pip-requirements.txt
    ```

4. **Initialize and update submodules.** Only when submodules have updated.

    Use Stuart for both first-time setup and subsequent submodule updates:

    ```bash
    stuart_setup -c Platforms/<Package>/PlatformBuild.py
    ```

5. **Initialize and update dependencies.** Only as needed when `ext_dep`s change.

    ```bash
    stuart_update -c Platforms/<Package>/PlatformBuild.py
    ```

6. **Compile firmware.**

    ```bash
    stuart_build -c Platforms/<Package>/PlatformBuild.py
    ```

    Use `stuart_build -c Platforms/<Package>/PlatformBuild.py -h` to see additional options like `--clean`.

7. **Running QEMU.**
    - Append `--FlashRom` to the build command and QEMU will run after the build completes, booting the new firmware.
    - Or use `--FlashOnly` to skip the build and launch QEMU with the last built firmware:

      ```bash
      stuart_build -c Platforms/<Package>/PlatformBuild.py --FlashOnly
      ```

```admonish info title="QEMU Notes"
- QEMU is provided on Windows via an external dependency located at `QemuPkg/Binaries`. QEMU must be manually
  downloaded on Linux.
- QEMU on Linux requires at least **version 9.0.2** when booting an operating system. If you are only booting to
  shell, matching the version of the Windows external dependency is acceptable.
- To override the external dependency on Windows, or the installed version on Linux, use `QEMU_PATH=<path>` on the
  command line.
- Q35 on Linux x86 hosts prefers KVM, with TCG as a fallback if KVM cannot initialize. The host must provide
  access to `/dev/kvm`; containers must expose that device. Use `QEMU_ACCEL=tcg` to explicitly select TCG.
- Platform CI, nightly OS boot, and nightly advanced logger runs explicitly select `QEMU_ACCEL=kvm` for Q35 on
  Linux hosts.
```

### Custom Build Options

| Option | Effect |
| -------- | -------- |
| `SHUTDOWN_AFTER_RUN=TRUE` | Outputs a `startup.nsh` file to the location mapped as `fs0` with `reset -s` as the final line. Used in CI in combination with `--FlashOnly` to run QEMU to the UEFI shell and then execute the contents of `startup.nsh`. |
| `QEMU_PATH=<path>` | Use a specific QEMU binary. |
| `QEMU_HEADLESS=TRUE` | Run QEMU with no display. CI servers run headless and require this; locally it is not needed. |
| `GDB_SERVER=<TCP port>` | Enables the QEMU GDB server at the provided TCP port. Connect a GDB client for hardware-level debugging. |
| `SERIAL_PORT=<TCP port>` | Enables the specified serial port. Primarily used to connect to the software debugger when enabled. |
| `ENABLE_NETWORK=TRUE` | Enables networking. Currently only supported on the Q35 platform. |
| `PATH_TO_OS=<path>` | Boots an OS image (VHDX or QCOW2) instead of stopping at the UEFI shell. |

`SERIAL_PORT` defaults:

- **Q35**: defaults to `None` to avoid unintended port conflicts in the pipeline. The
  [build_and_run_rust_binary.py](rapid_iteration.md) script defaults to port `50001`.
- **ARM Virt**: defaults to `None`. When set, a separate virtio serial port is exposed on the specified TCP port for
  use by the software debugger. Log output continues to be sent to stdio regardless of this setting, consistent with
  Q35 where the serial port is separate from `debugcon` used for logging.

### Passing Build Defines

To pass build defines through `stuart_build`, prepend `BLD_*_` to the define name and pass it on the command line.
`stuart_build` requires values to be assigned, so add a `=1` suffix for bare defines.

For example, to enable E1000 network support, instead of the traditional `-D E1000_ENABLE`:

```bash
stuart_build -c Platforms/<Package>/PlatformBuild.py BLD_*_E1000_ENABLE=1
```

## MM Crypto Entropy

Both platforms include `RngStandaloneMm` to provide `EFI_RNG_PROTOCOL` in MM for OneCrypto.
This is required even for ECDSA verification, which uses random blinding.
Q35 uses `BaseRngLib` for this driver. ArmVirt uses its existing timer-backed `RngLib`,
which is suitable for development only, not production entropy.

## Crypto Indicator Table

Both platforms publish the EFI Crypto Indicator Table (ECIT) at ReadyToBoot.
DXE image-verification records are collected directly; the MM-to-DXE bridge imports
authenticated-variable records before the collector seals the table. This wiring enables
capability reporting without changing Secure Boot acceptance policy.

The Standalone MM registration library must be linked into only one reporting MM module
per platform, currently `VariableStandaloneMm`.

`DumpCryptoIndicatorTable.efi` is built but not included in the firmware volume.
To validate either platform, create a shell startup script containing:

```text
map -r
fs0:
DumpCryptoIndicatorTable.efi
```

Run the matching firmware and copy the dump application to its shell filesystem:

```bash
stuart_build -c Platforms/<Package>/PlatformBuild.py TARGET=DEBUG \
  FILE_REGEX=DumpCryptoIndicatorTable.efi STARTUP_NSH=<path-to-script> \
  SHUTDOWN_AFTER_RUN=TRUE --FlashRom
```

Do not set `RUN_TESTS=TRUE`: the dump application does not produce JUnit results.
Check the output for a valid checksum and five feature entries: Secure Boot image
verification, image authorization, image revocation, database-update verification,
and database-update authorization. Verification-capability payloads must be nonempty;
table publication alone does not demonstrate successful provider queries or MM transport.
The staging-only mock PEI record is not included on these platforms.

## References

- [Installing and using Pytools](https://www.tianocore.org/edk2-pytool-extensions/using/install/)
- [Python virtual environments](https://docs.python.org/3/library/venv.html)

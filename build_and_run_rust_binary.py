# @file build_and_run_rust_binary.py
#
# Builds the Rust DXE Core (if it is selected), patches a EFI into QEMU
# platform firmware, and runs QEMU. This script is meant to be focused and fast
# for patching specific reference firmware images with a new Rust DXE Core. It
# is not meant to be a general purpose firmware patching tool.
#
# Copyright (c) Microsoft Corporation. All rights reserved.
# SPDX-License-Identifier: BSD-2-Clause-Patent
##

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import timeit
from datetime import datetime
from pathlib import Path
from typing import Dict

from Platforms.Common.Qemu import TestAppSupport
from Platforms.Common.Qemu.QemuCommandBuilder import QemuCommandBuilder
from Platforms.Common.Qemu.QemuCommandBuilder import QemuArchitecture
from Platforms.Common.Qemu.TlsTestServer import TlsTestServer

SCRIPT_DIR = Path(__file__).resolve().parent


def _create_shutdown_drive(dest_dir: Path) -> Path:
    """Creates a directory containing a startup.nsh script that shuts down the system.

    Args:
        dest_dir (Path): Directory to create startup.nsh in.

    Returns:
        Path: Path to the directory containing startup.nsh.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    (dest_dir / "startup.nsh").write_text("reset -s\n")
    return dest_dir


def _create_test_apps_drive(dest_dir: Path, test_apps_dir: Path) -> tuple[Path, list[str]]:
    """Creates a directory with the EFI test apps and a startup.nsh that runs them and then shuts down.

    The directory is recreated on every call so results from a previous run cannot be mistaken for new ones. QEMU
    mounts it read/write, so the JUnit results from the apps are readable from the host when QEMU exits.

    Args:
        dest_dir (Path): Directory to create the drive in.
        test_apps_dir (Path): Directory containing pre-compiled test apps (*.efi).

    Returns:
        tuple[Path, list[str]]: The drive directory and the names of the test apps it contains.
    """
    apps = sorted(p.name for p in test_apps_dir.glob("*.efi"))
    if not apps:
        raise ValueError(f"No *.efi test apps found in: {test_apps_dir}")

    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True)

    for app in apps:
        shutil.copy2(test_apps_dir / app, dest_dir / app)
    (dest_dir / "startup.nsh").write_text(TestAppSupport.build_startup_script(apps), newline="\n")
    return dest_dir, apps


def _normalize_platform(value: str) -> str:
    """Normalizes a user-supplied --platform value to the canonical internal name.

    - ARM Virt: Accepts case-insensitive variants such as "ArmVirt", "ARM_VIRT", and
      "ARMVIRT" and returns "ARM_VIRT".
    - Q35: Accepts as is.
    """
    normalized = value.upper().replace("_", "").replace("-", "")
    aliases = {
        "Q35": "Q35",
        "ARMVIRT": "ARM_VIRT",
    }
    if normalized not in aliases:
        raise argparse.ArgumentTypeError(
            f"invalid platform: {value!r} (choose from 'Q35', 'ArmVirt')"
        )
    return aliases[normalized]


def _parse_arguments() -> argparse.Namespace:
    """
    Parses command-line arguments for building and running Rust DXE Core.

    Args:
        --patina-dxe-core-repo (Path): Path to the QEMU Rust bin repository. Default is "../patina-dxe-core-qemu".
        --fw-patch-repo (Path): Path to the firmware patch repository. Default is "../patina-fw-patcher".
        --build-target (str): Build target, either DEBUG or RELEASE. Default is "DEBUG".
        --no-build (bool): Skip building the Rust DXE Core and use the pre-built binary. Default is False.
        --platform (str): QEMU platform such as Q35 or ArmVirt. Default is "Q35".
        --features (str): Feature set to pass to patina-dxe-core-qemu build

    Returns:
        argparse.Namespace: Parsed command-line arguments.
    """
    parser = argparse.ArgumentParser(
        description="Build and run Rust DXE Core.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--patina-dxe-core-repo",
        type=Path,
        default=Path("../patina-dxe-core-qemu"),
        help="Path to the QEMU Rust bin repository.",
    )
    parser.add_argument(
        "--crate-patch",
        action="append",
        type=Path,
        help="Additional repositories to patch the Patina DXE Core Repo with.",
        default=[],
    )
    parser.add_argument(
        "--config-file",
        "-c",
        type=Path,
        default=None,
        help="Path to a configuration file to use for patching. If not specified, "
        "the script will use the default configuration file for the selected platform.",
    )
    parser.add_argument(
        "--pre-compiled-rom",
        "-r",
        type=Path,
        default=None,
        help="A UEFI ROM file to patch. If not specified, the script will use the default "
        "UEFI ROM image for the platform target in the Build directory.",
    )
    parser.add_argument(
        "--custom-efi",
        "-e",
        type=Path,
        help="Path to a custom EFI to patch (instead of the Rust DXE Core).",
    )
    parser.add_argument(
        "--fw-patch-repo",
        type=Path,
        default=Path("../patina-fw-patcher"),
        help="Path to the firmware patch repository.",
    )
    parser.add_argument(
        "--qemu-path",
        "-q",
        type=Path,
        default=None,
        help="Path to the bin directory of the QEMU installation to use. If not specified, "
        "the script will use the default QEMU installation in the repo.",
    )
    parser.add_argument(
        "--build-target",
        "-b",
        type=str.upper,
        choices=["DEBUG", "RELEASE"],
        default="DEBUG",
        help="Build target, either DEBUG or RELEASE.",
    )
    parser.add_argument(
        "--platform",
        "-p",
        type=_normalize_platform,
        default="Q35",
        help="QEMU platform such as Q35 or ArmVirt. Accepts case-insensitive "
        "aliases (e.g. 'ARM_VIRT', 'ArmVirt', 'ARMVIRT').",
    )
    parser.add_argument(
        "--os",
        type=Path,
        default=None,
        help="Path to OS image to boot in QEMU.",
    )
    parser.add_argument(
        "--os-boot-device",
        type=str.lower,
        choices=["ssd", "usb"],
        default="ssd",
        help="Device type the --os image is attached as. USB boot also requires firmware built with USB boot "
        "priority.",
    )
    parser.add_argument(
        "--with-drive",
        type=Path,
        default=None,
        metavar="PATH",
        help="Attach an existing drive image or a directory exposed as a FAT drive."
    )
    parser.add_argument(
        "--serial-port",
        "-s",
        type=int,
        default=None,
        help="Port to use for serial communication.",
    )
    parser.add_argument(
        "--gdb-port",
        "-g",
        type=int,
        default=None,
        help="Port to use for GDB communication.",
    )
    parser.add_argument(
        "--features",
        "-f",
        type=str,
        default=None,
        help="Feature set for patina-dxe-core-qemu build",
    )
    parser.add_argument(
        "--no-build",
        "-n",
        action="store_true",
        default=False,
        help="Skip building the Rust DXE Core and use the pre-built binary at "
        "the expected output path in the repository that builds the binary. "
        "For example, the binary in the target binary directory relative to "
        "--patina-dxe-core-repo.",
    )
    parser.add_argument(
        "--do-not-exit-on-patina-test-failure",
        action="store_true",
        default=False,
        help="Pass --do-not-exit-on-patina-test-failure to not exit QEMU when a Patina test fails.",
    )
    parser.add_argument(
        "--monitor-port",
        "-m",
        type=int,
        default=None,
        help="Port to use for QEMU monitor communication.",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        default=False,
        help="Run QEMU without a display (headless mode).",
    )
    parser.add_argument(
        "--network",
        action="store_true",
        help="Attach a VirtIO NIC with isolated QEMU user networking (Q35 only).",
    )
    parser.add_argument(
        "--network-capture",
        type=Path,
        help="Write the Q35 NIC's traffic to a pcap file. Requires --network.",
    )
    parser.add_argument(
        "--guestfwd",
        action="append",
        default=[],
        metavar="RULE",
        help="Add a QEMU SLIRP guestfwd rule to --network (e.g. tcp:10.0.2.100:443-tcp:127.0.0.1:8443).",
    )
    parser.add_argument(
        "--tls-test-server",
        action="store_true",
        default=False,
        help="Start an ephemeral localhost TLS 1.3 HTTPS server forwarded to 10.0.2.100:443 and pass its Root CA via fw_cfg. Requires --network.",
    )
    parser.add_argument(
        "--no-patch",
        action="store_true",
        help="Boot the supplied --pre-compiled-rom as-is without building or patching the DXE Core.",
    )
    parser.add_argument(
        "--qemu-timeout",
        type=int,
        metavar="SECONDS",
        help="Stop QEMU and fail if it does not exit within this many seconds.",
    )
    parser.add_argument(
        "--no-reboot",
        action="store_true",
        default=False,
        help="Exit QEMU on guest reset instead of rebooting; combine with --no-shutdown to stop the VM.",
    )
    parser.add_argument(
        "--no-shutdown",
        action="store_true",
        default=False,
        help="Stop the VM on guest shutdown instead of exiting QEMU.",
    )
    parser.add_argument(
        "--shutdown-after-run",
        action="store_true",
        default=False,
        help="Mount a virtual drive containing a startup.nsh that issues `reset -s`, causing "
        "UEFI Shell to shut down automatically on boot. Useful for automated/CI runs.",
    )
    parser.add_argument(
        "--test-apps-dir",
        type=Path,
        default=None,
        help="Directory of pre-compiled EFI test apps (*.efi). The apps are run from the UEFI Shell, the system shuts "
        "down, and the JUnit results are read back. The script exits non-zero if any test fails or produces no result.",
    )
    parser.add_argument(
        "--test-results-file",
        type=Path,
        default=None,
        help="Write a JSON summary of the --test-apps-dir results to this path.",
    )

    args = parser.parse_args()
    return args


def _configure_settings(args: argparse.Namespace) -> Dict[str, Path]:
    """
    Configures the settings based on the provided command-line arguments.

    Args:
        args (argparse.Namespace): The command-line arguments provided to the script.

    Returns:
        Dict[str, Path]: A dictionary containing the configuration settings, including:
            - build_cmd: The command to build the Rust DXE core.
            - build_target: The build target (e.g., RELEASE or DEBUG).
            - code_fd: The path to the QEMU platform code FD file to patch.
            - config_file: The path to the configuration file for patching (None uses default).
            - custom_efi: Whether a custom EFI file was provided.
            - efi_file: The path to the EFI file to patch.
            - fw_patch_repo: The path to the patina-fw-patcher repo.
            - patch_cmd: The command to patch the firmware.
            - pre_compiled_rom: The path to the pre-compiled ROM file (if provided).
            - qemu_cmd: The command to run QEMU with the specified settings.
            - qemu_path: The path to the QEMU installation (None uses default).
            - patina_dxe_core_repo: The path to the patina-dxe-core-qemu repo.
            - ref_fd: The path to the file to use as a reference for patching.
            - skip_build: Whether to skip building the Rust DXE Core.
            - skip_patch: Whether to boot the supplied firmware without patching it.
            - qemu_timeout: Maximum QEMU run time in seconds (None disables the timeout).
            - test_apps: The test app drive directory and app names when --test-apps-dir is used (otherwise None).
            - test_results_file: Where to write the JSON test results summary (None to skip).
    """
    if args.with_drive is not None and not (args.with_drive.is_file() or args.with_drive.is_dir()):
        raise ValueError(f"Drive image or directory not found: {args.with_drive}")
    if args.no_patch:
        if not args.pre_compiled_rom:
            raise ValueError("--no-patch requires --pre-compiled-rom.")
        if (
            args.config_file or args.custom_efi or args.features or args.crate_patch
            or args.do_not_exit_on_patina_test_failure
        ):
            raise ValueError("--no-patch cannot be combined with DXE Core build or patch options.")
    if args.network and args.platform != "Q35":
        raise ValueError("--network is supported only on Q35.")
    if args.network_capture is not None and not args.network:
        raise ValueError("--network-capture requires --network.")
    if args.guestfwd and not args.network:
        raise ValueError("--guestfwd requires --network.")
    if args.tls_test_server and not args.network:
        raise ValueError("--tls-test-server requires --network.")
    if args.qemu_timeout is not None and args.qemu_timeout <= 0:
        raise ValueError("--qemu-timeout must be positive.")

    if args.test_apps_dir is not None:
        if not args.test_apps_dir.is_dir():
            raise ValueError(f"Test apps directory not found: {args.test_apps_dir}")
        if args.os or args.shutdown_after_run:
            raise ValueError("--test-apps-dir cannot be combined with --os or --shutdown-after-run.")
    elif args.test_results_file is not None:
        raise ValueError("--test-results-file requires --test-apps-dir.")

    tls_server = None

    if args.platform == "Q35":
        if args.pre_compiled_rom:
            code_fd = args.pre_compiled_rom
        else:
            code_fd = (
                SCRIPT_DIR
                / "Build"
                / "QemuQ35Pkg"
                / f"{args.build_target.upper()}_CLANGPDB"
                / "FV"
                / "QEMUQ35_CODE.fd"
            )
        ref_fd = code_fd.with_suffix(".ref.fd")
        if args.config_file:
            config_file = args.config_file
        else:
            config_file = args.fw_patch_repo / "Configs" / "QemuQ35.json"

        if args.custom_efi:
            efi_file = args.custom_efi
        else:
            efi_file = (
                args.patina_dxe_core_repo
                / "target"
                / "x86_64-unknown-uefi"
                / ("release" if args.build_target.lower() == "release" else "debug")
                / "qemu_q35_dxe_core.efi"
            )

        build_cmd = [
            "cargo",
            "make",
        ]

        if args.build_target.upper() == "RELEASE":
            build_cmd.append("q35-release")
        else:
            build_cmd.append("q35")

        for p in args.crate_patch:
            build_cmd.append("--crate-patch ")
            build_cmd.append(str(p.resolve()))

        if args.qemu_path:
            qemu_exec = args.qemu_path
        elif os.name == "nt":
            qemu_exec = str(
                SCRIPT_DIR
                / "QemuPkg"
                / "Binaries"
                / "qemu-win_extdep"
                / "qemu-system-x86_64"
            )
        else:
            qemu_exec = "/usr/local/bin/qemu-system-x86_64"

        var_store = str(code_fd.parent / "QEMUQ35_VARS.fd")
        rom_path = str(
            SCRIPT_DIR / "QemuPkg" / "Binaries" / "qemu-win_extdep" / "share"
        )

        qemu_cmd_builder = (
            QemuCommandBuilder(qemu_exec, QemuArchitecture.Q35)
            .with_cpu(core_count=2 if args.os and args.os_boot_device == "usb" and sys.platform == "linux" else 4)
            .with_machine()
            .with_memory(8192 if args.os else 2048)
            .with_firmware(code_fd, var_store)
            .with_rom_path(rom_path)
            .with_usb_controller()
            .with_usb_mouse()
            .with_storage(args.os, args.os_boot_device)
            .with_display(not args.headless)
            .with_gdb_server(args.gdb_port)
            .with_serial_port(args.serial_port)
            .with_monitor_port(args.monitor_port)
            .with_accel(single_thread=not args.os)
        )

        if args.network:
            netdev_opts = ["user", "id=net0", "restrict=on"]
            for rule in args.guestfwd:
                netdev_opts.append(f"guestfwd={rule}")
            if args.tls_test_server:
                tls_server = TlsTestServer().start()
                netdev_opts.append(f"guestfwd={tls_server.guestfwd_arg}")
                qemu_cmd_builder.with_custom("-fw_cfg", tls_server.fw_cfg_arg)
            # Use the platform's SNP driver, not a second driver from a PCI option ROM.
            qemu_cmd_builder.with_custom(
                "-netdev", ",".join(netdev_opts),
                "-device", "virtio-net-pci,netdev=net0,romfile=",
            )
            if args.network_capture is not None:
                qemu_cmd_builder.with_custom(
                    "-object", f"filter-dump,id=net_trace,netdev=net0,file={args.network_capture}",
                )
        else:
            qemu_cmd_builder.with_network(enabled=False)

        if args.shutdown_after_run:
            shutdown_drive = _create_shutdown_drive(
                SCRIPT_DIR / "Build" / "shutdown_drive"
            )
            qemu_cmd_builder = qemu_cmd_builder.with_virtual_drive(str(shutdown_drive))

        patch_cmd = [
            "python",
            "patch.py",
            "-c",
            str(config_file),
            "-i",
            str(efi_file),
            "-r",
            str(ref_fd),
            "-o",
            str(code_fd),
        ]
    elif args.platform == "ARM_VIRT":
        if args.pre_compiled_rom:
            code_fd = args.pre_compiled_rom
        else:
            code_fd = (
                SCRIPT_DIR
                / "Build"
                / "QemuArmVirtPkg"
                / f"{args.build_target.upper()}_CLANGPDB"
                / "FV"
                / "QEMU_EFI.fd"
            )
        ref_fd = code_fd.with_suffix(".ref.fd")
        if args.config_file:
            config_file = args.config_file
        else:
            config_file = args.fw_patch_repo / "Configs" / "QemuArmVirt.json"
        if args.custom_efi:
            efi_file = args.custom_efi
        else:
            efi_file = (
                args.patina_dxe_core_repo
                / "target"
                / "aarch64-unknown-uefi"
                / ("release" if args.build_target.lower() == "release" else "debug")
                / "qemu_armvirt_dxe_core.efi"
            )

        build_cmd = [
            "cargo",
            "make",
        ]

        if args.build_target.upper() == "RELEASE":
            build_cmd.append("armvirt-release")
        else:
            build_cmd.append("armvirt")

        for p in args.crate_patch:
            build_cmd.append("--crate-patch ")
            build_cmd.append(str(p.resolve()))

        if args.qemu_path:
            qemu_exec = args.qemu_path
            qemu_dir = str(Path(qemu_exec).parent / "share")
        elif os.name == "nt":
            qemu_exec = str(
                SCRIPT_DIR
                / "QemuPkg"
                / "Binaries"
                / "qemu-win_extdep"
                / "qemu-system-aarch64.exe"
            )
            qemu_dir = str(
                SCRIPT_DIR
                / "QemuPkg"
                / "Binaries"
                / "qemu-win_extdep"
                / "share"
            )
        else:
            qemu_exec = "/usr/local/bin/qemu-system-aarch64"
            qemu_dir = "/usr/local/share/qemu"

        if not Path(qemu_exec).is_file():
            raise FileNotFoundError(f"QEMU executable not found at: {qemu_exec}")

        # This is an attempt to minimize the number of script parameters and should cover most setups. If this turns
        # out to be a problem, we can always add a QEMU_DIR script parameter.
        if not Path(qemu_dir).is_dir():
            qemu_dir = str(Path(qemu_exec).parent)

        secure_fd = str(code_fd.parent / "SECURE_FLASH0.fd")
        rom_path = str(
            SCRIPT_DIR / "QemuPkg" / "Binaries" / "qemu-win_extdep" / "share"
        )

        qemu_cmd_builder = (
            QemuCommandBuilder(qemu_exec, QemuArchitecture.ARM_VIRT)
            .with_cpu(core_count=2)
            .with_machine()
            .with_memory(8192 if args.os else 2048)
            .with_firmware(secure_fd, code_fd)
            .with_rom_path(rom_path)
            .with_usb_controller()
            .with_usb_mouse()
            .with_usb_keyboard()
            .with_storage(args.os, args.os_boot_device)
            .with_display(not args.headless)
            .with_network(enabled=False)
            .with_gdb_server(args.gdb_port)
            .with_serial_port(None, log_files=["secure_mm.log"])
            .with_virtio_serial(args.serial_port)
            .with_monitor_port(args.monitor_port)
            .with_accel(single_thread=not args.os)
        )

        if args.shutdown_after_run:
            shutdown_drive = _create_shutdown_drive(
                SCRIPT_DIR / "Build" / "shutdown_drive"
            )
            qemu_cmd_builder = qemu_cmd_builder.with_virtual_drive(str(shutdown_drive))

        patch_cmd = [
            "python",
            "patch.py",
            "-c",
            str(config_file),
            "-i",
            str(efi_file),
            "-r",
            str(ref_fd),
            "-o",
            str(code_fd),
        ]
    else:
        raise ValueError(f"Unsupported platform: {args.platform}")

    if args.no_reboot:
        qemu_cmd_builder = qemu_cmd_builder.with_no_reboot()
    if args.no_shutdown:
        qemu_cmd_builder = qemu_cmd_builder.with_no_shutdown()

    if args.with_drive is not None:
        qemu_cmd_builder = qemu_cmd_builder.with_virtual_drive(str(args.with_drive))

    test_apps = None
    if args.test_apps_dir is not None:
        drive_dir, app_names = _create_test_apps_drive(SCRIPT_DIR / "Build" / "test_apps_drive", args.test_apps_dir)
        qemu_cmd_builder = qemu_cmd_builder.with_virtual_drive(str(drive_dir))
        test_apps = {"drive_dir": drive_dir, "apps": app_names}

    pass_through_args = []
    if args.features is not None:
        pass_through_args.extend(["--features", str(args.features)])
    if args.do_not_exit_on_patina_test_failure:
        pass_through_args.extend(["--exclude-features", "exit_on_patina_test_failure"])
    if pass_through_args:
        build_cmd.append("--")
        build_cmd.extend(pass_through_args)

    (executable, qemu_args) = qemu_cmd_builder.build()

    logging.info("QEMU Command: " + str(executable) + " " + " ".join(qemu_args))
    return {
        "build_cmd": build_cmd,
        "build_target": args.build_target,
        "code_fd": code_fd,
        "custom_efi": args.custom_efi is not None,
        "efi_file": efi_file,
        "fw_patch_repo": args.fw_patch_repo,
        "patch_cmd": patch_cmd,
        "qemu_cmd": [executable] + qemu_args,
        "patina_dxe_core_repo": args.patina_dxe_core_repo,
        "ref_fd": ref_fd,
        "skip_build": args.no_build or args.no_patch,
        "skip_patch": args.no_patch,
        "qemu_timeout": args.qemu_timeout,
        "test_apps": test_apps,
        "test_results_file": args.test_results_file,
        "tls_server": tls_server,
        "toolchain": "CLANGPDB",
    }


def _print_configuration(settings: Dict[str, Path]) -> None:
    """
    Prints the current configuration settings.

    Args:
        settings (Dict[str, Path]): A dictionary containing configuration settings.
            - 'build_target': The build target.
            - 'custom_efi': Path to a custom EFI file to patch (instead of the Rust DXE Core).
            - 'efi_file': Path to the .efi file to patch.
            - 'fw_patch_repo': Path to the patina-fw-patcher repo.
            - 'qemu_cmd': The command to run QEMU with the specified settings.
            - 'patina_dxe_core_repo': Path to the patina-dxe-core-qemu repo.
            - 'skip_build': Whether the build step is being skipped.
            - 'toolchain': The toolchain being used.
    """
    logging.info("== Current Configuration ==")
    logging.info(
        f" - QEMU Rust Bin Repo (patina-dxe-core-qemu): {settings['patina_dxe_core_repo']}"
    )
    logging.info(
        f" - {'Custom EFI' if settings['custom_efi'] else 'DXE Core'}: {settings['efi_file']}"
    )
    logging.info(f" - Code FD File: {settings['code_fd']}")
    logging.info(f" - FW Patch Repo: {settings['fw_patch_repo']}")
    logging.info(f" - Build Target: {settings['build_target']}")
    logging.info(f" - Toolchain: CLANGPDB")
    logging.info(f" - Skip Build: {settings['skip_build']}")
    logging.info(f" - Skip Patch: {settings['skip_patch']}")
    logging.info(f" - QEMU Command Line: {settings['qemu_cmd']}")


def _build_rust_dxe_core(settings: Dict[str, Path]) -> None:
    """
    Build the Rust DXE Core based on the provided settings.

    Args:
        settings (Dict[str, Path]): A dictionary containing the build settings.
            - 'build_cmd' (Path): The command to execute for building the Rust DXE Core.
            - 'build_target' (str): The target build type.
    """
    logging.info("[1]. Building Rust DXE Core...\n")

    # Run from the patina-dxe-core-qemu directory so that rustup picks up its
    # rust-toolchain.toml.
    try:
        subprocess.run(
            settings["build_cmd"],
            check=True,
            cwd=settings["patina_dxe_core_repo"],
        )
    except subprocess.CalledProcessError as e:
        logging.error(f"Build failed with error #{e.returncode}.")
        sys.exit(e.returncode)


def _patch_rust_binary(settings: Dict[str, Path]) -> None:
    """
    Patches the binary by copying the reference firmware directory if it does not exist
    and running the specified patch command.

    Args:
        settings (Dict[str, Path]): A dictionary containing the following keys:
            - 'code_fd': Path to patch output FD file.
            - 'custom_efi': Whether a custom EFI file was provided.
            - 'fw_patch_repo': Path to the patina-fw-patcher repo.
            - 'patch_cmd': Command to run for patching.
            - 'ref_fd': Path to patch input (reference) FD file.
    """
    logging.info(
        f"[2]. Patching {'Custom EFI' if settings['custom_efi'] else 'Rust DXE Core'}...\n"
    )

    shutil.copy(settings["code_fd"], settings["ref_fd"])

    subprocess.run(settings["patch_cmd"], cwd=settings["fw_patch_repo"], check=True)
    settings["ref_fd"].unlink()


def _run_qemu(settings: Dict[str, Path]) -> None:
    """
    Runs QEMU with the specified settings.

    """
    logging.info("[3]. Running QEMU...\n")
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        STD_INPUT_HANDLE = -10
        std_handle = kernel32.GetStdHandle(STD_INPUT_HANDLE)
        original_mode = ctypes.c_uint()
        if std_handle != 0:
            if not kernel32.GetConsoleMode(std_handle, ctypes.byref(original_mode)):
                std_handle = None

    # Known benign QEMU exit codes:
    #   0xC00000FD (STATUS_STACK_OVERFLOW)   - QEMU on Windows after guest reset -s
    #   33                                   - QEMU isa-debug-exit success value
    BENIGN_QEMU_EXIT_CODES = {0xC00000FD, 33}

    try:
        subprocess.run(settings["qemu_cmd"], check=True, timeout=settings["qemu_timeout"])
    except subprocess.CalledProcessError as e:
        if e.returncode not in BENIGN_QEMU_EXIT_CODES:
            raise
    finally:
        if os.name == "nt" and std_handle and original_mode.value:
            # Restore the console mode for Windows as QEMU garbles it
            kernel32.SetConsoleMode(std_handle, original_mode.value)


def _report_test_results(settings: Dict[str, Path]) -> int:
    """
    Reads the JUnit results the test apps wrote to the test app drive, logs them, and writes a JSON summary (optional).

    Args:
        settings (Dict[str, Path]): The configuration settings (see _configure_settings).

    Returns:
        int: The number of failed test cases plus test apps that produced no usable result.
    """
    test_apps = settings["test_apps"]
    summary = TestAppSupport.collect_results(test_apps["drive_dir"], test_apps["apps"])

    logging.info("[4]. Test App Results\n")
    for app in summary["apps"]:
        if not app["result_found"]:
            logging.error(f"{app['name']}: no usable result file was produced")
            continue
        passed = sum(1 for case in app["cases"] if case["result"] == "pass")
        logging.info(f"{app['name']}: {passed}/{len(app['cases'])} cases passed")
        for case in app["cases"]:
            if case["result"] == "fail":
                logging.error(f"  FAIL {case['name']}: {case['message']}")

    if settings["test_results_file"]:
        settings["test_results_file"].parent.mkdir(parents=True, exist_ok=True)
        settings["test_results_file"].write_text(json.dumps(summary, indent=2), encoding="utf-8")

    return TestAppSupport.count_failures(summary)


def main() -> None:
    """
    Main function to build, patch, and run the Rust DXE core.

    """
    start_time = timeit.default_timer()

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.DEBUG)

    stdout_logger_handler = logging.StreamHandler(sys.stdout)
    stdout_logger_handler.set_name("stdout_logger_handler")
    stdout_logger_handler.setLevel(logging.INFO)
    stdout_logger_handler.setFormatter(logging.Formatter("%(message)s"))
    root_logger.addHandler(stdout_logger_handler)

    logging.info("Patina Rust Binary Build and Runner")

    args = _parse_arguments()

    try:
        settings = _configure_settings(args)
    except ValueError as e:
        logging.error(f"Error: {e}")
        exit(1)

    _print_configuration(settings)

    try:
        if not settings["custom_efi"] and not settings["skip_build"]:
            build_start_time = timeit.default_timer()
            _build_rust_dxe_core(settings)
            build_end_time = timeit.default_timer()
            logging.info(
                f"Rust DXE Core Build Time: {build_end_time - build_start_time:.2f} seconds.\n"
            )
        elif settings["skip_build"]:
            logging.info("[1]. Skipping build.\n")

        if settings["skip_patch"]:
            logging.info("[2]. Skipping patch, using firmware as-is.\n")
        else:
            _patch_rust_binary(settings)
        end_time = timeit.default_timer()
        logging.info(
            f"Total time to get to kick off QEMU: {end_time - start_time:.2f} seconds.\n"
        )
        qemu_start_time = timeit.default_timer()
        _run_qemu(settings)
        qemu_end_time = timeit.default_timer()
        logging.info(
            f"QEMU Run Time: {qemu_end_time - qemu_start_time:.3f} seconds.\n"
        )

        if settings["test_apps"]:
            failures = _report_test_results(settings)
            if failures:
                logging.error(f"{failures} test failure(s) detected.")
                exit(1)

        if settings["tls_server"] is not None:
            srv = settings["tls_server"]
            logging.info(
                f"TlsTestServer summary: handled={srv.requests_handled}, "
                f"versions={srv.negotiated_versions}, ciphers={srv.negotiated_ciphers}"
            )
            if srv.requests_handled == 0:
                logging.error("TlsTestServer did not receive any valid /hello TLS 1.3 requests from the guest.")
                exit(1)
    except subprocess.CalledProcessError as e:
        logging.error(f"Failed with error #{e.returncode}.")
        exit(e.returncode)
    except subprocess.TimeoutExpired as e:
        logging.error(f"QEMU did not exit within {e.timeout} seconds.")
        exit(1)
    finally:
        if settings["tls_server"] is not None:
            settings["tls_server"].stop()


if __name__ == "__main__":
    main()

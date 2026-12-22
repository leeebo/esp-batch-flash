#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ESP Batch Flash command line interface
"""

import os
import sys
import time
import argparse
import signal
import json
import re
import uuid
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from . import __version__
from .base import (
    IS_WINDOWS, IS_LINUX, IS_MACOS,
    check_dependencies, find_flash_args_file, find_local_bin_files,
    validate_images, parse_flash_args, flash_device, find_serial_ports,
    FlashProgress, device_progress, progress_output_lock, progress_lock
)

# Default configuration
MAX_PARALLEL = 20

# Import mock functionality from internal module
from .mock import get_mock_serial_ports, mock_flash_device

def select_ports(available, requested, windows):
    def key(port):
        if windows:
            return "COM" + port if port.isdecimal() else port.upper()
        return os.path.normpath(port)

    index = {key(port): port for port in available}
    names = [key(p.strip()) for p in requested.split(",")]
    if len(index) != len(available) or len(names) != len(set(names)):
        raise ValueError("Ambiguous or duplicate port")
    missing = [name for name in names if name not in index]
    if missing:
        raise ValueError(f"Unavailable ports: {missing}")
    return [index[name] for name in names]


def main():
    work_dir = os.getcwd()
    # Set up window resize handler (for Unix-like systems only)
    if not IS_WINDOWS:
        try:
            # Register signal handler for window resize events
            if hasattr(signal, 'SIGWINCH'):  # Make sure SIGWINCH is available
                signal.signal(signal.SIGWINCH, FlashProgress.handle_window_resize)
        except (AttributeError, ValueError):
            # Signal might not be available on all platforms
            pass
    
    print(f"ESP-IDF Flash All Devices Tool v{__version__}")
    print("----------------------------------------------")
    if IS_WINDOWS:
        print("Note: On Windows only physically connected COM ports will be detected\n")
    elif IS_LINUX:
        print("Note: On Linux only ttyUSB and ttyACM devices will be detected as ESP programming ports\n")
    elif IS_MACOS:
        print("Note: On macOS only common ESP device ports will be detected\n")
    
    parser = argparse.ArgumentParser(description='Flash firmware to all ttyUSB/COM devices using parallel processing')
    parser.add_argument('--max-parallel', type=int, default=MAX_PARALLEL, help='Maximum number of parallel flash operations')
    parser.add_argument('--flash-args', type=str, help='Path to flash_args file (auto-detected if not specified)')
    parser.add_argument('--chip', type=str, default='auto', help='Target chip type (auto, esp32, esp32c3, esp32c6, etc.)')
    parser.add_argument('--bin', type=str, help='Specify a specific bin file to flash (format: addr:file.bin)')
    parser.add_argument('--scan-bins', action='store_true', help='Scan for bin files in the script directory and prompt for flash addresses')
    parser.add_argument('--ports', type=str, help='Comma-separated list of specific ports to use (e.g. "COM3,COM5" on Windows or "/dev/ttyUSB0,/dev/ttyUSB1" on Linux)')
    parser.add_argument('--interactive', action='store_true', help='Show an interactive menu to select which detected ports to use')
    parser.add_argument('--no-progress', action='store_true', help='Disable progress bars (useful for terminals that do not support ANSI escape codes)')
    parser.add_argument('--baud', type=int, default=1152000, help='Baud rate for flashing (default: 1152000)')
    parser.add_argument('--mock', action='store_true', help='Run in mock mode without real ESP devices')
    parser.add_argument('--mock-ports', type=int, default=3, help='Number of mock ports to simulate in mock mode')
    parser.add_argument('--skip-deps-check', action='store_true', help='Skip dependencies check (useful in mock mode)')
    parser.add_argument('--version', action='version', version=f'%(prog)s {__version__}')
    parser.add_argument("--lot", default="manual", help="Log group")
    parser.add_argument("--log-dir", default="log")
    parser.add_argument("--timeout", type=int, default=600, help="Per-device timeout (seconds)")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", args.lot):
        parser.error("Invalid lot")
    if min(args.max_parallel, args.baud, args.timeout, args.mock_ports) < 1:
        parser.error("Expected positive numbers")
    run = uuid.uuid4().hex
    log_dir = Path(args.log_dir) / args.lot / run
    try:
        log_dir.mkdir(parents=True)
        events = log_dir / "events.jsonl"
        events.touch(exist_ok=False)
        if args.mock and not args.flash_args and not args.bin and not args.scan_bins and not any(
            (Path(path) / "flash_args").is_file() for path in (".", "build")
        ):
            sample = log_dir / "sample.bin"
            sample.write_bytes(b"offline mock")
            flash_options, binary_files = [], [("0x0", str(sample))]
        else:
            file = args.flash_args or find_flash_args_file(work_dir)[0]
            flash_options, binary_files = parse_flash_args(file, os.path.dirname(file), work_dir)
    except (OSError, ValueError) as error:
        parser.error(str(error))

    # If requested, check for bin files in the script directory
    if args.scan_bins:
        # Only search in current working directory for bin files
        local_bins = find_local_bin_files(work_dir)
            
        if local_bins:
            print("\nWould you like to include these local bin files for flashing?")
            for i, bin_file in enumerate(local_bins):
                bin_name = os.path.basename(bin_file)
                print(f"{i+1}. {bin_name}")
            
            selections = input("\nEnter bin numbers to include (comma separated) or 'all': ")
            if selections.lower().strip() == 'all':
                selected_bins = list(range(len(local_bins)))
            else:
                selected_bins = [int(x.strip())-1 for x in selections.split(',') if x.strip().isdigit()]
            
            for idx in selected_bins:
                if 0 <= idx < len(local_bins):
                    address = input(f"Enter flash address for {os.path.basename(local_bins[idx])} (e.g. 0x10000): ")
                    if address.strip():
                        binary_files.append((address.strip(), local_bins[idx]))
    
    try:
        if args.bin is not None:
            addr, name = args.bin.split(":", 1)
            binary_files.append((addr, os.path.abspath(name)))
        validate_images(binary_files)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    if not args.mock:
        check_dependencies()
    print(f"Run logs: {log_dir}")

    # Show what will be flashed
    print(f"\nFlash options: {' '.join(flash_options)}")
    print(f"Binary files to flash:")
    for addr, path in binary_files:
        print(f"  - {addr}: {path}")
    print()
    
    # Find all serial ports (or use mock ports if in mock mode)
    if args.mock:
        all_usb_devices = get_mock_serial_ports(args.mock_ports)
        print(f"Running in MOCK MODE with {len(all_usb_devices)} simulated devices")
    else:
        all_usb_devices = find_serial_ports()
    
    if not all_usb_devices:
        print("No USB devices found. Please connect your ESP32 devices or use --mock mode.")
        sys.exit(1)
    
    # Determine which devices to use based on command-line arguments
    usb_devices = []
    
    # If specific ports are specified via command line
    if args.ports is not None:
        try:
            usb_devices = select_ports(all_usb_devices, args.ports, IS_WINDOWS)
        except ValueError as error:
            parser.error(str(error))

    # If interactive mode is enabled
    elif args.interactive:
        print("\nAvailable USB devices:")
        for i, device in enumerate(all_usb_devices):
            print(f"  [{i+1}] {device}")
        
        print("\nSelect devices to flash (comma-separated numbers, 'all' for all devices):")
        selection = input("> ").strip().lower()
        
        if selection == 'all':
            usb_devices = all_usb_devices
        else:
            try:
                # Parse the selection indices (1-based)
                indices = [int(idx.strip())-1 for idx in selection.split(',') if idx.strip()]
                # Get the corresponding devices
                if any(i < 0 or i >= len(all_usb_devices) for i in indices):
                    raise ValueError
                usb_devices = [all_usb_devices[i] for i in indices]
            except ValueError:
                print("Invalid selection. Please enter numbers separated by commas.")
                sys.exit(1)
        
        if not usb_devices:
            print("No devices selected. Exiting.")
            sys.exit(1)
    
    # If no specific selection method, use all detected devices
    else:
        usb_devices = all_usb_devices
    
    print("\nSelected devices for flashing:")
    for device in usb_devices:
        print(f"  - {device}")
    print()
    
    if len(set(usb_devices)) != len(usb_devices):
        parser.error("Duplicate selection")

    # Process devices in parallel
    print(f"Starting parallel flashing process (max {args.max_parallel} concurrent tasks)...")
    
    # Record start time
    start_time = time.time()
    
    # Clear any previous progress information, ensure no duplicate progress bars
    with progress_lock:
        device_progress.clear()  # Add this line to ensure clearing progress data before each run

    # Determine whether to show progress bars or not
    show_progress = not args.no_progress

    # Create blank lines for progress bars (one per device) if showing progress
    if show_progress:
        with progress_output_lock:
            for _ in range(len(usb_devices)):
                print()  # Print empty lines to reserve space for progress bars
                
    # Start the flashing tasks in parallel
    with ThreadPoolExecutor(max_workers=args.max_parallel) as executor:
        # Submit all tasks - use mock function if in mock mode
        flash_func = mock_flash_device if args.mock else flash_device
        futures = [executor.submit(flash_func, device, flash_options, binary_files, log_dir, args.chip, args.baud, **({} if args.mock else {"timeout": args.timeout})) for device in usb_devices]
        
        # Monitor and update progress while tasks are running
        all_done = False
        try:
            while not all_done:
                # Print progress bars for all devices if enabled
                if show_progress:
                    FlashProgress.print_progress_bars()
                
                # Check if all tasks are done
                all_done = all(future.done() for future in futures)
                
                # Sleep briefly to avoid excessive CPU usage
                time.sleep(0.2)
                
            # Print final progress state if showing progress
            if show_progress:
                FlashProgress.print_progress_bars()
                # Move cursor past the progress bars
                print("\n")
            
            success_count = failed_count = 0
            print("Flash results:")
            with events.open("a", encoding="utf-8") as stream:
                for device, future in zip(usb_devices, futures):
                    try:
                        result = future.result()
                        ok = isinstance(result, tuple) and len(result) == 2 and result[0] is True
                    except Exception:
                        ok = False
                    code = "PASS" if ok else "FAILED"
                    success_count += int(ok)
                    failed_count += int(not ok)
                    print(f"{device}: {code}")
                    print(json.dumps(dict(lot=args.lot, run=run, port=device, code=code)), file=stream)
                print(json.dumps(dict(lot=args.lot, run=run, code="SUMMARY",
                                      passed=success_count, failed=failed_count)), file=stream)

        except KeyboardInterrupt:
            print("\n\n⚠️  Interrupted by user! Cancelling tasks...")
            for future in futures:
                future.cancel()
            with events.open("a", encoding="utf-8") as stream:
                for port in usb_devices:
                    print(json.dumps(dict(lot=args.lot, run=run, port=port, code="INTERRUPTED")), file=stream)
            sys.exit(1)
    
    # Count total devices
    total_devices = len(usb_devices)
    
    # Calculate total time
    total_time = time.time() - start_time
    minutes = int(total_time // 60)
    seconds = int(total_time % 60)
    
    # Print summary report
    print()
    print("========================================")
    print("📊 Flash Task Summary Report")
    print("========================================")
    print(f"⏱️  Total Time: {minutes} minutes {seconds} seconds")
    print()
    print(f"🔧 Flash Parameters:")
    print(f"   - Baud Rate: {args.baud}")
    print(f"   - Chip Type: {args.chip}")
    print(f"   - Flash Options: {' '.join(flash_options)}")
    print()
    print(f"📦 Binary Files:")
    for addr, path in binary_files:
        size = os.path.getsize(path)
        print(f"   - {addr}: {path} ({size:,} bytes)")
    print()
    print(f"🔍 Total devices: {total_devices}")
    print(f"✅ Success count: {success_count}")
    print(f"❌ Failed count: {failed_count}")
    print(f"⚠️ Unprocessed count: {total_devices - success_count - failed_count}")
    print("========================================")
    print()
    
    # Return exit code 1 if any failures, otherwise 0
    sys.exit(1 if failed_count > 0 else 0)


if __name__ == "__main__":
    main() 
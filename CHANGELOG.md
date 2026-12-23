# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.3.0] - Unreleased

### Added

- Add a desktop station with an eight-slot simulator, package previews, lot limits, rework tracking and Excel/CSV exports.
- Add local administrator setup and an opt-in Linux USB workflow for configured ESP32-P4 camera boards.
- Verify board identity, protected partitions, image readback, camera frames and the running firmware before recording a USB pass.

### Changed

- Validate the CLI image set and requested ports before programming. Record per-device terminal results and a summary in each run directory.

## [0.2.0] - 2025-05-21

### Added
- Enhanced Flash Task Summary Report with:
  - Total flashing time statistics
  - Detailed flash parameters (baud rate, chip type, flash options)
  - Binary file information (address, path, size)
  - Improved device statistics display

### Changed
- Improved summary report formatting with emoji icons for better readability
- Reorganized summary report sections for better information hierarchy

### Fixed
- None

### Security
- None

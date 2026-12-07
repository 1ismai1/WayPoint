# CV -- Alex Example

**Location:** Waterloo, ON, Canada (GTA / Hamilton / Ottawa / Vancouver / US J-1 eligible)
**Email:** candidate@example.com
**Portfolio:** https://alex-example.dev
**GitHub:** https://github.com/alex-example

## Summary

Computer Engineering undergraduate targeting 4-month or 8-month Firmware Engineering, Embedded Systems, Silicon/Post-Silicon Validation, and Hardware/PCB Design Co-op / Internship roles. Hands-on experience writing register-level bare-metal C/C++ for STM32 (ARM Cortex-M4), designing custom PCBs in Altium Designer and KiCad, implementing FreeRTOS/DMA telemetry pipelines, and automating hardware fault-injection validation in Python and Go.

## Target Co-op Terms & Constraints

- **Eligible Terms:** 4-month or 8-month co-op / internship terms only (Summer 2027 May–Aug, Winter/Spring 2027 Jan–May). Not available for 12-month or 16-month co-ops.
- **Target Domains:** Semiconductors, Automotive/Robotics, Commercial Hardware, Embedded Systems, Post-Silicon Validation.
- **Excluded Sectors:** Defense & military-industrial contractors.

## Projects

### Secure Dual-A/B OTA Firmware Bootloader (STM32)
- Architected a fail-safe dual-bank (A/B) Over-The-Air bootloader in bare-metal C on STM32 Cortex-M4 with custom linker scripts and VTOR vector table relocation.
- Implemented hardware-accelerated CRC32 image verification, atomic slot metadata commits, and automatic rollback on watchdog/boot failure.
- Built a Go chunked firmware signing and delivery server paired with Python serial fault-injection tests simulating mid-flash power loss and packet corruption.

### Bare-Metal STM32 IMU Data Logger & Custom Altium PCB Shield
- Designed a custom STM32 IMU sensor shield in Altium Designer (schematic capture, multi-layer PCB layout, SPI/I2C routing, power filtering, and hardware bring-up).
- Developed register-level (no HAL) C firmware running FreeRTOS tasks with DMA-driven SPI/ADC acquisition and FatFS SD-card logging.
- Engineered SD power-cycling recovery state machines and timer calibration achieving `<0.06%` clock drift across extended logging runs, verified via logic analyzer captures.

## Skills

- **Embedded & Firmware:** Bare-metal C, C++, ARM Cortex-M4 (STM32), ESP32, FreeRTOS, DMA, FatFS, Bootloaders (VTOR, CRC32), Register-level Drivers
- **Hardware & Protocols:** Altium Designer, KiCad, PCB Layout & Bring-up, Verilog, FPGA (Quartus, Intel DE10), SPI, I2C, UART, ADC, Logic Analyzers, Oscilloscopes
- **Software & Validation:** Python, Go, Linux, Git, Hardware-in-the-Loop Fault Injection, Pytest

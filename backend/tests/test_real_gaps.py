from app.services.gatekeeper import real_gaps

JD = (
    "Electrical Engineering Intern. Work on PLC programming, SCADA and HMI development "
    "for mine hoist systems. Knowledge of industrial automation is an asset."
)
PROFILE = {"core_stack": ["STM32", "FreeRTOS", "bare-metal C/C++", "Altium PCB design", "I2C/SPI/UART"]}


def test_drops_own_skills_and_things_not_in_posting():
    missing = ["PLC", "SCADA", "STM32", "FreeRTOS", "bare-metal C/C++", "Altium", "DMA",
               "OTA bootloader", "HMI development", "mine hoist", "industrial automation"]
    assert real_gaps(missing, JD, PROFILE) == [
        "PLC", "SCADA", "HMI development", "mine hoist", "industrial automation"
    ]


def test_keeps_real_gap_even_if_profile_empty():
    assert real_gaps(["PLC"], JD, {}) == ["PLC"]

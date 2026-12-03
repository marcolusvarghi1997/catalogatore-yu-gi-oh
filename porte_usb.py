"""Identificazione USB condivisa da diagnostica e minimonitor."""


def display_turing(porta):
    return ((porta.vid, porta.pid) == (0x1A86, 0x5722)
            or porta.serial_number in {"USB35INCHIPS", "USB35INCHIPSV2"})

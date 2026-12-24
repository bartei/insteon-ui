"""Insteon product catalog — devcat/subcat -> model, description, category.

Ported from the pyinsteon IPDB (the same catalog Home Assistant uses). A getId
reply gives (devcat, subcat); we resolve the exact product when we know the
subcat and fall back to a devcat-level default otherwise (as HA does). The
``category`` drives which of our device classes we instantiate and which
controls the UI shows.
"""

from __future__ import annotations

from dataclasses import dataclass

# functional categories
DIMMER = "dimmer"
SWITCH = "switch"
KEYPAD = "keypad"
FANLINC = "fanlinc"
PLM = "plm"
THERMOSTAT = "thermostat"
SENSOR = "sensor"
IOLINC = "iolinc"
REMOTE = "remote"
IRRIGATION = "irrigation"
OUTLET = "outlet"
UNKNOWN = "unknown"


@dataclass(frozen=True)
class Product:
    model: str
    description: str
    category: str


def _p(model: str, desc: str, cat: str) -> Product:
    return Product(model, desc, cat)


# Exact (devcat, subcat) -> Product. Transcribed from the pyinsteon 1.8.1 IPDB
# (https://github.com/pyinsteon/pyinsteon, pyinsteon/device_types/ipdb.py), except:
# 01.34 and 03.37 keep our model number, 02.3A and 02.44 aren't in pyinsteon, and
# its EZPool (06.00) and placeholder (FF.xx) entries are left out.
# pyinsteon's licence applies to this table:
#
# MIT License
#
# Copyright (c) 2019 Tom Harris
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
CATALOG: dict[tuple[int, int], Product] = {
    # --- 0x00 Generalized controllers / remotes ---
    (0x00, 0x04): _p("2430", "ControLinc", REMOTE),
    (0x00, 0x05): _p("2440", "RemoteLinc", REMOTE),
    (0x00, 0x06): _p("2830", "ICON Tabletop Controller", REMOTE),
    (0x00, 0x08): _p("", "EZBridge/EZServer", REMOTE),
    (0x00, 0x09): _p("2442", "SignaLinc", REMOTE),
    (0x00, 0x0A): _p("", "Poolux LCD Controller", REMOTE),
    (0x00, 0x0B): _p("2443", "Range Extender", REMOTE),
    (0x00, 0x0C): _p("", "IES Color Touchscreen", REMOTE),
    (0x00, 0x10): _p("2444A2WH4", "Mini Remote - 4 Scene", REMOTE),
    (0x00, 0x11): _p("2444A3", "Mini Remote - Switch", REMOTE),
    (0x00, 0x12): _p("2444A2WH8", "Mini Remote - 8 Scene", REMOTE),
    (0x00, 0x14): _p("2342-432", "Mini Remote - 4 Scene", REMOTE),
    (0x00, 0x15): _p("2342-442", "Mini Remote - Switch", REMOTE),
    (0x00, 0x16): _p("2342-422", "Mini Remote - 8 Scene", REMOTE),
    (0x00, 0x17): _p("2342-532", "Mini Remote - 4 Scene", REMOTE),
    (0x00, 0x18): _p("2342-522", "Mini Remote - 8 Scene", REMOTE),
    (0x00, 0x19): _p("2342-542", "Mini Remote - Switch", REMOTE),
    (0x00, 0x1A): _p("2342-222", "Mini Remote - 8 Scene", REMOTE),
    (0x00, 0x1B): _p("2342-232", "Mini Remote - 4 Scene", REMOTE),
    (0x00, 0x1C): _p("2342-242", "Mini Remote - Switch", REMOTE),
    (0x00, 0x1D): _p("2992-222", "Range Extender", REMOTE),
    # --- 0x01 Dimmable lighting ---
    (0x01, 0x00): _p("2456D3", "LampLinc Dimmer", DIMMER),
    (0x01, 0x01): _p("2476D", "SwitchLinc Dimmer", DIMMER),
    (0x01, 0x02): _p("2475D", "In-LineLinc Dimmer", DIMMER),
    (0x01, 0x03): _p("2876D", "ICON Dimmer Switch", DIMMER),
    (0x01, 0x04): _p("2476DH", "SwitchLinc Dimmer (High Wattage)", DIMMER),
    (0x01, 0x05): _p("2484DWH8", "KeypadLinc Countdown Timer", KEYPAD),
    (0x01, 0x06): _p("2456D2", "LampLinc Dimmer", DIMMER),
    (0x01, 0x07): _p("2856D2B", "ICON LampLinc", DIMMER),
    (0x01, 0x09): _p("2486DWH6", "KeypadLinc Dimmer 6-button", KEYPAD),
    (0x01, 0x0A): _p("2886D", "ICON In-Wall Controller", KEYPAD),
    (0x01, 0x0B): _p("2632-422", "Dimmer Module", DIMMER),
    (0x01, 0x0C): _p("2486DWH8", "KeypadLinc Dimmer", KEYPAD),
    (0x01, 0x0D): _p("2454D", "SocketLinc", DIMMER),
    (0x01, 0x0E): _p("2457D2", "LampLinc Dimmer", DIMMER),
    (0x01, 0x0F): _p("2632-432", "Dimmer Module", DIMMER),
    (0x01, 0x11): _p("2632-442", "Dimmer Module", DIMMER),
    (0x01, 0x12): _p("2632-522", "Dimmer Module", DIMMER),
    (0x01, 0x13): _p("2676D-B", "SwitchLinc Dimmer (Lixar)", DIMMER),
    (0x01, 0x17): _p("2466DW", "ToggleLinc Dimmer", DIMMER),
    (0x01, 0x18): _p("2474D", "ICON SwitchLinc Dimmer In-line Companion", DIMMER),
    (0x01, 0x19): _p("2476D", "SwitchLinc Dimmer", DIMMER),
    (0x01, 0x1A): _p("2475D", "In-LineLinc Dimmer", DIMMER),
    (0x01, 0x1B): _p("2486DWH6", "KeypadLinc Dimmer 6-button", KEYPAD),
    (0x01, 0x1C): _p("2486DWH8", "KeypadLinc Dimmer 8-button", KEYPAD),
    (0x01, 0x1D): _p("2476DH", "SwitchLinc Dimmer (High Wattage)", DIMMER),
    (0x01, 0x1E): _p("2876D", "ICON Dimmer Switch", DIMMER),
    (0x01, 0x1F): _p("2466DW", "ToggleLinc Dimmer", DIMMER),
    (0x01, 0x20): _p("2477D", "SwitchLinc Dimmer (Dual-Band)", DIMMER),
    (0x01, 0x21): _p("2472DWH", "OutletLinc Dimmer", DIMMER),
    (0x01, 0x22): _p("2457D2X", "LampLinc Dimmer", DIMMER),
    (0x01, 0x23): _p("2457D2", "LampLinc EZ", DIMMER),
    (0x01, 0x24): _p("2474DWH", "SwitchLinc 2-Wire Dimmer", DIMMER),
    (0x01, 0x25): _p("2475DA2", "INSTEON Ballast Dimmer", DIMMER),
    (0x01, 0x27): _p("4701", "Wall Dimmer", DIMMER),
    (0x01, 0x29): _p("4703", "Wall Keypad Dimmer", KEYPAD),
    (0x01, 0x2A): _p("4705", "Plug-in Dimmer", DIMMER),
    (0x01, 0x2B): _p("4711", "Wall Dimmer 1000W", DIMMER),
    (0x01, 0x2C): _p("4712", "In-Line Dimmer", DIMMER),
    (0x01, 0x2D): _p("2477DH", "SwitchLinc Dimmer (High Wattage)", DIMMER),
    (0x01, 0x2E): _p("2475F", "FanLinc", FANLINC),
    (0x01, 0x2F): _p("2484DST6", "KeypadLinc Schedule Timer w/ Dimmer", KEYPAD),
    (0x01, 0x30): _p("2476D", "SwitchLinc Dimmer", DIMMER),
    (0x01, 0x31): _p("2478D", "SwitchLinc Dimmer 240V", DIMMER),
    (0x01, 0x32): _p("2475DA1", "In-LineLinc Dimmer", DIMMER),
    (0x01, 0x34): _p("2452-222", "DIN Rail Dimmer", DIMMER),
    (0x01, 0x35): _p("2442-222", "Micro Dimmer", DIMMER),
    (0x01, 0x36): _p("2452-422", "DIN Rail Dimmer", DIMMER),
    (0x01, 0x37): _p("2452-522", "DIN Rail Dimmer", DIMMER),
    (0x01, 0x38): _p("2442-422", "Micro Dimmer", DIMMER),
    (0x01, 0x39): _p("2442-522", "Micro Dimmer", DIMMER),
    (0x01, 0x3A): _p("2672-222", "LED Bulb", DIMMER),
    (0x01, 0x3B): _p("2672-422", "LED Bulb", DIMMER),
    (0x01, 0x3C): _p("2672-522", "LED Bulb", DIMMER),
    (0x01, 0x3D): _p("2446-422", "Ballast Dimmer", DIMMER),
    (0x01, 0x3E): _p("2446-522", "Ballast Dimmer", DIMMER),
    (0x01, 0x3F): _p("2447-422", "Fixture Dimmer", DIMMER),
    (0x01, 0x40): _p("2447-522", "Fixture Dimmer", DIMMER),
    (0x01, 0x41): _p("2334-222", "KeypadLinc Dimmer 8-button", KEYPAD),
    (0x01, 0x42): _p("2334-232", "KeypadLinc Dimmer 6-button", KEYPAD),
    (0x01, 0x49): _p("2674-222", "LED PAR38 Bulb", DIMMER),
    (0x01, 0x4A): _p("2674-422", "LED PAR38 Bulb (EU)", DIMMER),
    (0x01, 0x4B): _p("2672-522", "LED Bulb", DIMMER),
    (0x01, 0x4C): _p("2672-522", "LED Bulb", DIMMER),
    (0x01, 0x4D): _p("2672-522", "LED Bulb", DIMMER),
    (0x01, 0x4E): _p("2674-422", "LED PAR38 Bulb", DIMMER),
    (0x01, 0x4F): _p("2672-522", "LED PAR38 Bulb", DIMMER),
    (0x01, 0x57): _p("PS01", "i3 Paddle Dimmer", DIMMER),
    (0x01, 0x58): _p("DS01", "i3 Dial", DIMMER),
    (0x01, 0x59): _p("KP014", "i3 Keypad 4-button", KEYPAD),
    # --- 0x02 Switched lighting ---
    (0x02, 0x05): _p("2486SWH8", "KeypadLinc On/Off 8-button", KEYPAD),
    (0x02, 0x06): _p("2456S3E", "Outdoor ApplianceLinc", SWITCH),
    (0x02, 0x07): _p("2456S3T", "TimerLinc", SWITCH),
    (0x02, 0x08): _p("2473SWH", "OutletLinc Relay", OUTLET),
    (0x02, 0x09): _p("2456S3", "ApplianceLinc", SWITCH),
    (0x02, 0x0A): _p("2476S", "SwitchLinc Relay", SWITCH),
    (0x02, 0x0B): _p("2876S", "ICON On/Off Switch", SWITCH),
    (0x02, 0x0C): _p("2856S3B", "ICON Appliance Module", SWITCH),
    (0x02, 0x0D): _p("2466SW", "ToggleLinc Relay", SWITCH),
    (0x02, 0x0E): _p("2476ST", "SwitchLinc Relay Countdown Timer", SWITCH),
    (0x02, 0x0F): _p("2486SWH6", "KeypadLinc On/Off", KEYPAD),
    (0x02, 0x10): _p("2475S", "In-LineLinc Relay", SWITCH),
    (0x02, 0x11): _p("", "EZSwitch30", SWITCH),
    (0x02, 0x12): _p("2474S", "In-LineLinc Relay", SWITCH),
    (0x02, 0x13): _p("2676R-B", "Icon SwitchLinc Relay (Lixar)", SWITCH),
    (0x02, 0x14): _p("2475S2", "In-LineLinc Relay w/ Sense", SWITCH),
    (0x02, 0x15): _p("2476S", "SwitchLinc Relay with Sense", SWITCH),
    (0x02, 0x16): _p("2876S", "ICON On/Off Switch", SWITCH),
    (0x02, 0x17): _p("2856S3B", "ICON Appliance Module", SWITCH),
    (0x02, 0x18): _p("2494S220", "SwitchLinc 220V Relay", SWITCH),
    (0x02, 0x19): _p("2494S220", "SwitchLinc 220V Relay", SWITCH),
    (0x02, 0x1A): _p("2466SW", "ToggleLinc On/Off", SWITCH),
    (0x02, 0x1C): _p("2476S", "SwitchLinc Relay", SWITCH),
    (0x02, 0x1E): _p("2487S", "KeypadLinc On/Off", KEYPAD),
    (0x02, 0x1F): _p("2475SDB", "In-LineLinc On/Off", SWITCH),
    (0x02, 0x20): _p("4704", "Wall Keypad Switch", KEYPAD),
    (0x02, 0x21): _p("4707", "Outlet Switch", OUTLET),
    (0x02, 0x22): _p("4713", "In-Line Switch", SWITCH),
    (0x02, 0x23): _p("4702", "Wall Switch", SWITCH),
    (0x02, 0x24): _p("4102", "Wall Keypad Switch 277V", KEYPAD),
    (0x02, 0x25): _p("2484SWH8", "Keypad Countdown Timer 8-button", KEYPAD),
    (0x02, 0x26): _p("2485SWH6", "KeypadLinc Schedule Timer On/Off Switch", KEYPAD),
    (0x02, 0x29): _p("2476ST", "SwitchLinc Relay Countdown Timer", SWITCH),
    (0x02, 0x2A): _p("2477S", "SwitchLinc Relay (Dual-Band)", SWITCH),
    (0x02, 0x2B): _p("2475SDB-50", "In-LineLinc On/Off", SWITCH),
    (0x02, 0x2C): _p("2487S", "KeypadLinc On/Off (Dual-Band)", KEYPAD),
    (0x02, 0x2D): _p("2633-422", "On/Off Module", SWITCH),
    (0x02, 0x2E): _p("2453-222", "DIN Rail On/Off", SWITCH),
    (0x02, 0x2F): _p("2443-222", "Micro On/Off", SWITCH),
    (0x02, 0x30): _p("2633-432", "On/Off Module", SWITCH),
    (0x02, 0x31): _p("2443-422", "Micro On/Off", SWITCH),
    (0x02, 0x32): _p("2443-522", "Micro On/Off", SWITCH),
    (0x02, 0x33): _p("2453-422", "DIN Rail On/Off", SWITCH),
    (0x02, 0x34): _p("2453-522", "DIN Rail On/Off", SWITCH),
    (0x02, 0x35): _p("2633-442", "On/Off Module", SWITCH),
    (0x02, 0x36): _p("2633-522", "On/Off Module", SWITCH),
    (0x02, 0x37): _p("2635-222", "On/Off Module", SWITCH),
    (0x02, 0x38): _p("2634-222", "On/Off Outdoor Module", SWITCH),
    (0x02, 0x39): _p("2663-222", "On/Off Outlet", OUTLET),
    (0x02, 0x3A): _p("2487S", "KeypadLinc On/Off 8-button", KEYPAD),
    (0x02, 0x3F): _p("WR01", "i3 Outlet", OUTLET),
    (0x02, 0x44): _p("2487S", "KeypadLinc On/Off", KEYPAD),
    # --- 0x03 Network bridges / PLM / hub ---
    (0x03, 0x01): _p("2414S", "PowerLinc Serial", PLM),
    (0x03, 0x02): _p("2414U", "PowerLinc USB", PLM),
    (0x03, 0x03): _p("", "ICON PLC Serial", PLM),
    (0x03, 0x04): _p("", "ICON PLC USB", PLM),
    (0x03, 0x05): _p("2412S", "PowerLinc Serial Modem", PLM),
    (0x03, 0x06): _p("2411R", "IRLinc Receiver", PLM),
    (0x03, 0x07): _p("2411T", "IRLinc Transmitter", PLM),
    (0x03, 0x0B): _p("2412U", "PowerLinc USB Modem", PLM),
    (0x03, 0x0D): _p("", "SimpleHomeNet EZX10RF", PLM),
    (0x03, 0x0F): _p("", "EZX10IR", PLM),
    (0x03, 0x10): _p("2412N", "SmartLinc Hub", PLM),
    (0x03, 0x11): _p("2413S", "PowerLinc Serial Modem (Dual-Band)", PLM),
    (0x03, 0x13): _p("2412UH", "PowerLinc USB Modem", PLM),
    (0x03, 0x14): _p("2412SH", "PowerLinc Serial Modem", PLM),
    (0x03, 0x15): _p("2413U", "PowerLinc USB Modem (Dual-Band)", PLM),
    (0x03, 0x18): _p("2243-222", "Central Controller", PLM),
    (0x03, 0x19): _p("2413SH", "PowerLinc Serial Modem", PLM),
    (0x03, 0x1A): _p("2413UH", "PowerLinc USB Modem", PLM),
    (0x03, 0x1B): _p("2423A4", "iGateway", PLM),
    (0x03, 0x1F): _p("2448A7", "USB Adapter", PLM),
    (0x03, 0x20): _p("2448A7", "USB Adapter", PLM),
    (0x03, 0x21): _p("2448A7H", "USB Adapter", PLM),
    (0x03, 0x22): _p("4706A", "Central Controller Interface", PLM),
    (0x03, 0x23): _p("2448A7H", "USB Adapter", PLM),
    (0x03, 0x24): _p("2448A7T", "TouchLinc", PLM),
    (0x03, 0x27): _p("2448A7T", "TouchLinc", PLM),
    (0x03, 0x2B): _p("2242-222", "Hub", PLM),
    (0x03, 0x2C): _p("2243-442", "Central Controller", PLM),
    (0x03, 0x2D): _p("2243-522", "Central Controller", PLM),
    (0x03, 0x2E): _p("2242-422", "Hub", PLM),
    (0x03, 0x2F): _p("2242-522", "Hub", PLM),
    (0x03, 0x30): _p("2242-442", "Hub", PLM),
    (0x03, 0x31): _p("2242-232", "Hub", PLM),
    (0x03, 0x32): _p("2242-222", "Hub", PLM),
    (0x03, 0x33): _p("2245-555", "Hub", PLM),
    (0x03, 0x34): _p("2245-442", "Hub", PLM),
    (0x03, 0x35): _p("2245-422", "Hub", PLM),
    (0x03, 0x36): _p("2245-522", "Hub", PLM),
    (0x03, 0x37): _p("2245-222", "Insteon Hub (2014+)", PLM),
    # --- 0x04 Irrigation ---
    (0x04, 0x00): _p("31270", "EZRain Sprinkler Controller", IRRIGATION),
    # --- 0x05 Climate ---
    (0x05, 0x00): _p("", "Broan SMSC080 Exhaust Fan", THERMOSTAT),
    (0x05, 0x01): _p("", "EZTherm", THERMOSTAT),
    (0x05, 0x02): _p("", "Broan SMSC110 Exhaust Fan", THERMOSTAT),
    (0x05, 0x03): _p("2441V", "Thermostat Adapter", THERMOSTAT),
    (0x05, 0x04): _p("", "EZTherm", THERMOSTAT),
    (0x05, 0x05): _p("", "Broan, Venmar, BEST Rangehoods", THERMOSTAT),
    (0x05, 0x07): _p("2441ZTH", "Wireless Thermostat", THERMOSTAT),
    (0x05, 0x08): _p("2441TH", "Thermostat", THERMOSTAT),
    (0x05, 0x09): _p("4715", "7 Day Thermostat", THERMOSTAT),
    (0x05, 0x0A): _p("2441ZTH", "Wireless Thermostat", THERMOSTAT),
    (0x05, 0x0B): _p("2441TH", "Thermostat", THERMOSTAT),
    (0x05, 0x0E): _p("2491T1E", "Integrated Remote Control Thermostat", THERMOSTAT),
    (0x05, 0x0F): _p("2732-422", "Thermostat (EU)", THERMOSTAT),
    (0x05, 0x10): _p("2732-522", "Thermostat (AUS)", THERMOSTAT),
    (0x05, 0x11): _p("2732-432", "Thermostat (EU)", THERMOSTAT),
    (0x05, 0x12): _p("2732-532", "Thermostat (AUS)", THERMOSTAT),
    (0x05, 0x13): _p("2732-232", "Thermostat Heat Pump", THERMOSTAT),
    (0x05, 0x14): _p("2732-432", "Thermostat Heat Pump", THERMOSTAT),
    (0x05, 0x15): _p("2732-532", "Thermostat Heat Pump", THERMOSTAT),
    (0x05, 0x16): _p("2441TH", "Insteon Thermostat", THERMOSTAT),
    (0x05, 0x17): _p("2732-422", "Insteon Thermostat", THERMOSTAT),
    (0x05, 0x18): _p("2732-522", "Insteon Thermostat", THERMOSTAT),
    # --- 0x07 Sensors / actuators ---
    (0x07, 0x00): _p("2450", "I/O Linc", IOLINC),
    (0x07, 0x01): _p("", "EZSns1W", IOLINC),
    (0x07, 0x02): _p("", "EZIO8T I/O Module", IOLINC),
    (0x07, 0x03): _p("", "EZIO2X4", IOLINC),
    (0x07, 0x04): _p("", "EZIO8SA", IOLINC),
    (0x07, 0x05): _p("", "EZSnsRF", IOLINC),
    (0x07, 0x06): _p("", "EZISnsRf", IOLINC),
    (0x07, 0x07): _p("", "EZIO6I", IOLINC),
    (0x07, 0x08): _p("", "EZIO4O", IOLINC),
    (0x07, 0x09): _p("2423A5", "SynchroLinc", SENSOR),
    (0x07, 0x0D): _p("2450-50-60", "I/O Linc", IOLINC),
    (0x07, 0x0E): _p("2248-222", "I/O Module", IOLINC),
    (0x07, 0x0F): _p("2248-422", "I/O Module", IOLINC),
    (0x07, 0x10): _p("2248-442", "I/O Module", IOLINC),
    (0x07, 0x11): _p("2248-522", "I/O Module", IOLINC),
    # --- 0x09 Energy management ---
    (0x09, 0x00): _p("", "EZEnergy", SENSOR),
    (0x09, 0x01): _p("", "OnSitePro Leak Detector", SENSOR),
    (0x09, 0x02): _p("", "OnSitePro Control Valve", SENSOR),
    (0x09, 0x07): _p("2423A1", "iMeter Solo", SENSOR),
    (0x09, 0x0A): _p("2477SA1", "220V/240V 30 AMP Load Controller Normally Open", SENSOR),
    (0x09, 0x0B): _p("2477SA2", "220V/240V 30 AMP Load Controller Normally Closed", SENSOR),
    (0x09, 0x0D): _p("2441TH", "Energy Display", SENSOR),
    (0x09, 0x10): _p("4700", "Network Hub", SENSOR),
    # --- 0x0E Window coverings ---
    (0x0E, 0x00): _p("", "Somfy Drape Controller RF Bridge", SWITCH),
    (0x0E, 0x01): _p("2444-222", "Micro Open/Close", SWITCH),
    (0x0E, 0x02): _p("2444-422", "Micro Open/Close", SWITCH),
    (0x0E, 0x03): _p("2444-522", "Micro Open/Close", SWITCH),
    # --- 0x0F Access control ---
    (0x0F, 0x00): _p("", "Weiland Doors Central Drive and Controller", SENSOR),
    (0x0F, 0x01): _p("", "Weiland Doors Secondary Central Drive", SENSOR),
    (0x0F, 0x02): _p("", "Weiland Doors Assist Drive", SENSOR),
    (0x0F, 0x03): _p("", "Weiland Doors Elevation Drive", SENSOR),
    (0x0F, 0x04): _p("", "GarageHawk Garage Unit", SENSOR),
    (0x0F, 0x05): _p("", "GarageHawk Remote Unit", SENSOR),
    (0x0F, 0x06): _p("2458A1", "MorningLinc", SENSOR),
    (0x0F, 0x07): _p("2863-222", "Deadbolt", SENSOR),
    (0x0F, 0x08): _p("2863-422", "Deadbolt", SENSOR),
    (0x0F, 0x09): _p("2863-522", "Deadbolt", SENSOR),
    (0x0F, 0x0A): _p("2862-222", "Lock Controller", SENSOR),
    # --- 0x10 Security / health / safety ---
    (0x10, 0x01): _p("2842-222", "Motion Sensor", SENSOR),
    (0x10, 0x02): _p("2843-222", "Open/Close Sensor", SENSOR),
    (0x10, 0x03): _p("4716", "Motion Sensor", SENSOR),
    (0x10, 0x04): _p("2842-422", "Motion Sensor (EU)", SENSOR),
    (0x10, 0x05): _p("2842-522", "Motion Sensor (AUS)", SENSOR),
    (0x10, 0x06): _p("2843-422", "Open/Close Sensor (EU)", SENSOR),
    (0x10, 0x07): _p("2843-522", "Open/Close Sensor (AUS)", SENSOR),
    (0x10, 0x08): _p("2852-222", "Leak Sensor", SENSOR),
    (0x10, 0x09): _p("2843-232", "Door Sensor", SENSOR),
    (0x10, 0x0A): _p("2982-222", "Smoke Bridge", SENSOR),
    (0x10, 0x11): _p("2845-222", "Door Sensor", SENSOR),
    (0x10, 0x14): _p("2845-422", "Door Sensor (EU)", SENSOR),
    (0x10, 0x15): _p("2845-522", "Door Sensor (AUS)", SENSOR),
    (0x10, 0x16): _p("2844-222", "Motion Sensor II", SENSOR),
}

# Devcat-level fallback when the exact subcat isn't in the table.
DEVCAT_DEFAULT: dict[int, Product] = {
    0x00: _p("", "Generalized Controller", REMOTE),
    0x01: _p("", "Dimmable Lighting", DIMMER),
    0x02: _p("", "Switched Lighting", SWITCH),
    0x03: _p("", "Insteon Modem / Hub", PLM),
    0x04: _p("", "Irrigation Controller", IRRIGATION),
    0x05: _p("", "Thermostat", THERMOSTAT),
    0x07: _p("", "Sensor / Actuator", IOLINC),
    0x09: _p("", "Energy Management", SENSOR),
    0x0E: _p("", "Window Covering", SWITCH),
    0x0F: _p("", "Access Control", SENSOR),
    0x10: _p("", "Security / Health / Safety", SENSOR),
}

#: functional category -> a device-class model our registry can instantiate
CATEGORY_MODEL: dict[str, str] = {
    DIMMER: "2477D",
    FANLINC: "2477D",
    SWITCH: "2477S",
    OUTLET: "2477S",
    KEYPAD: "2487S",
    PLM: "2413U",
}


def identify(dev_cat: int, sub_cat: int) -> Product:
    """Resolve a product from (devcat, subcat), falling back to the devcat."""
    exact = CATALOG.get((dev_cat, sub_cat))
    if exact is not None:
        return exact
    default = DEVCAT_DEFAULT.get(dev_cat)
    if default is not None:
        return default
    return _p("", "Unknown Insteon Device", UNKNOWN)


def functional_model(product: Product) -> str:
    """The device-class model we instantiate for this product's category.

    Categories we don't control yet (thermostat, sensor, iolinc, ...) resolve to
    ``"generic"`` — the ALDB still reads/links, just without a control panel.
    """
    return CATEGORY_MODEL.get(product.category, "generic")

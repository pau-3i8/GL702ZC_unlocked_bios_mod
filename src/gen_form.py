#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Generates BadRamForm.vfr and BadRamStrings.uni: StrGather needs literal tokens, so C macros cannot do this.

Usage: python3 -I gen_form.py OUTDIR
"""
import sys

SLOTS = 16
out = sys.argv[1]

vfr = ['#include <Guid/HiiPlatformSetupFormset.h>', '#include <Uefi/UefiMultiPhase.h>', '#include "BadRamConfig.h"', '',
       'formset', '  guid = BAD_RAM_FORMSET_GUID,', '  title = STRING_TOKEN(STR_TITLE),', '  help = STRING_TOKEN(STR_HELP),',
       '  classguid = EFI_HII_PLATFORM_SETUP_FORMSET_GUID,', '',
       '  efivarstore BAD_RAM_CONFIG,', '    attribute = 0x07,', '    name = BadRamConfig,', '    guid = BAD_RAM_VAR_GUID;', '',
       '  form formid = 1, title = STRING_TOKEN(STR_TITLE);',
       '    subtitle text = STRING_TOKEN(STR_STATUS);', '    subtitle text = STRING_TOKEN(STR_HOWTO);', '',
       '    checkbox varid = BadRamConfig.Enabled,', '      prompt = STRING_TOKEN(STR_ENABLED),', '      help = STRING_TOKEN(STR_ENABLED_HELP),',
       '      default = 1,', '    endcheckbox;', '']
uni = ['#langdef en-US "English"', '',
       '#string STR_TITLE         #language en-US "Bad RAM Pages"',
       '#string STR_HELP          #language en-US "Marks defective RAM pages so no operating system uses them."',
       '#string STR_STATUS        #language en-US "Status not available"',
       '#string STR_HOWTO         #language en-US "Page = address minus last 3 hex digits."',
       '#string STR_ENABLED       #language en-US "Enable reservation"',
       '#string STR_ENABLED_HELP  #language en-US "Turn off to ignore every range, including the flash base list. Changes apply after reboot."',
       '#string STR_START_HELP    #language en-US "First bad page. Example: address 0x123456000 is page 123456. 0 = empty slot."',
       '#string STR_END_HELP      #language en-US "Last bad page, inclusive. 0 = same as first page."']
for i in range(SLOTS):
    n = i + 1
    for field, tok, label, h in (("Start", f"STR_S{n}", f"Slot {n}: first page", "STR_START_HELP"),
                                 ("End", f"STR_E{n}", f"Slot {n}: last page", "STR_END_HELP")):
        vfr += [f'    numeric varid = BadRamConfig.{field}[{i}],', f'      prompt = STRING_TOKEN({tok}),', f'      help = STRING_TOKEN({h}),',
                '      flags = DISPLAY_UINT_HEX,', '      minimum = 0,', '      maximum = 0xFFFFFFFF,', '      step = 0,', '      default = 0,', '    endnumeric;']
        uni.append(f'#string {tok:<17} #language en-US "{label}"')
vfr += ['  endform;', 'endformset;', '']
open(f"{out}/BadRamForm.vfr", "w").write("\n".join(vfr))
open(f"{out}/BadRamStrings.uni", "w").write("\n".join(uni) + "\n")

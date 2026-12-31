// SPDX-License-Identifier: MIT
/** Shared layout between the driver and its Setup form. **/
#ifndef BAD_RAM_CONFIG_H_
#define BAD_RAM_CONFIG_H_

#define BAD_RAM_FORMSET_GUID \
  { 0x1FFF4DE9, 0x901D, 0x4FCA, { 0xA5, 0xCA, 0x67, 0x83, 0x24, 0x0D, 0x79, 0x27 } }
#define BAD_RAM_VAR_GUID \
  { 0xE9D3471D, 0xE967, 0x444D, { 0x8B, 0xAB, 0xA7, 0x11, 0x4A, 0x65, 0x5D, 0xCE } }
#define BAD_RAM_BASE_FILE_GUID \
  { 0x869B1EEF, 0x1B57, 0x4656, { 0x83, 0xCA, 0x3E, 0xB4, 0x52, 0x97, 0x82, 0xBE } }

#define BAD_RAM_SLOTS  16

// Values are page numbers (address >> 12): AMITSE has no 64-bit numeric precedent in this ROM.
#pragma pack(1)
typedef struct {
  UINT8     Enabled;
  UINT8     Reserved[3];
  UINT32    Start[BAD_RAM_SLOTS];
  UINT32    End[BAD_RAM_SLOTS];     // Last bad page, inclusive. 0 means same as Start.
} BAD_RAM_CONFIG;
#pragma pack()

#endif

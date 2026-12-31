// SPDX-License-Identifier: MIT
/** @file
  Marks defective RAM pages as EfiUnusableMemory before any OS loads, so every OS skips them.

  Sources: "BadRamConfig" NV variable (edited in Setup) plus an optional base list in flash.
  Results are published in the volatile "BadRamStatus" variable and on the Setup page.
  shortcut: pages already in use when this driver runs stay reported as failed, not moved;
  hooking GetMemoryMap would cover them, add it only if real hardware reports failures.
**/
#include <Uefi.h>
#include <Protocol/DevicePath.h>
#include <Library/BaseLib.h>
#include <Library/BaseMemoryLib.h>
#include <Library/DebugLib.h>
#include <Library/DevicePathLib.h>
#include <Library/DxeServicesLib.h>
#include <Library/HiiLib.h>
#include <Library/MemoryAllocationLib.h>
#include <Library/PrintLib.h>
#include <Library/UefiBootServicesTableLib.h>
#include <Library/UefiRuntimeServicesTableLib.h>
#include "BadRamConfig.h"

#define MIN_PAGE       0x100ULL      // Below 1 MiB belongs to legacy boot structures.
#define MAX_RANGE      0x40000ULL    // 1 GiB per range: larger is a typo or a failed module.
#define MAX_TOTAL      0x100000ULL   // 4 GiB overall.
#define BASE_MAGIC     SIGNATURE_32 ('B', 'R', 'A', 'M')
#define MAX_BASE       8
#define NV_ATTRS       (EFI_VARIABLE_NON_VOLATILE | EFI_VARIABLE_BOOTSERVICE_ACCESS | EFI_VARIABLE_RUNTIME_ACCESS)

typedef enum { SlotEmpty, SlotReserved, SlotPartial, SlotRejected, SlotFailed } SLOT_RESULT;

#pragma pack(1)
typedef struct {
  UINT32    Reserved;
  UINT32    Partial;
  UINT32    Rejected;
  UINT32    Failed;
  UINT64    PagesReserved;
  UINT8     Slot[BAD_RAM_SLOTS];       // SLOT_RESULT per Setup slot.
  UINT8     Base[MAX_BASE];            // SLOT_RESULT per flash base entry.
} BAD_RAM_STATUS;

typedef struct {
  UINT32    Magic;
  UINT32    Count;
  UINT32    Range[MAX_BASE * 2];       // Start, End pairs.
} BAD_RAM_BASE;

typedef struct {
  VENDOR_DEVICE_PATH          Vendor;
  EFI_DEVICE_PATH_PROTOCOL    End;
} BAD_RAM_DEVICE_PATH;
#pragma pack()

extern UINT8  BadRamFormBin[];
extern UINT8  BadRamDxeStrings[];

STATIC EFI_GUID  mVarGuid      = BAD_RAM_VAR_GUID;
STATIC EFI_GUID  mFormsetGuid  = BAD_RAM_FORMSET_GUID;
STATIC EFI_GUID  mBaseFileGuid = BAD_RAM_BASE_FILE_GUID;
STATIC UINT64    mTotalPages;

STATIC BAD_RAM_DEVICE_PATH  mDevicePath = {
  {
    { HARDWARE_DEVICE_PATH, HW_VENDOR_DP, { (UINT8)sizeof (VENDOR_DEVICE_PATH), 0 } },
    BAD_RAM_FORMSET_GUID
  },
  { END_DEVICE_PATH_TYPE, END_ENTIRE_DEVICE_PATH_SUBTYPE, { END_DEVICE_PATH_LENGTH, 0 } }
};

/** True when Page lies in an EfiUnusableMemory descriptor, such as one from an overlapping slot. **/
STATIC
BOOLEAN
PageAlreadyMarked (
  IN UINT64  Page
  )
{
  UINTN                  Size = 0, Key, DescSize;
  UINT32                 DescVer;
  EFI_MEMORY_DESCRIPTOR  *Map, *Desc;
  BOOLEAN                Found = FALSE;

  if (gBS->GetMemoryMap (&Size, NULL, &Key, &DescSize, &DescVer) != EFI_BUFFER_TOO_SMALL) {
    return FALSE;
  }

  Size += 4 * DescSize;
  Map   = AllocatePool (Size);
  if (Map == NULL) {
    return FALSE;
  }

  if (!EFI_ERROR (gBS->GetMemoryMap (&Size, Map, &Key, &DescSize, &DescVer))) {
    for (Desc = Map; (UINT8 *)Desc < (UINT8 *)Map + Size; Desc = (EFI_MEMORY_DESCRIPTOR *)((UINT8 *)Desc + DescSize)) {
      if ((Desc->Type == EfiUnusableMemory) &&
          (Page << 12 >= Desc->PhysicalStart) &&
          (Page << 12 < Desc->PhysicalStart + EFI_PAGES_TO_SIZE (Desc->NumberOfPages)))
      {
        Found = TRUE;
        break;
      }
    }
  }

  FreePool (Map);
  return Found;
}

/** Validates and reserves one inclusive page range, reporting the outcome. **/
STATIC
SLOT_RESULT
ReserveRange (
  IN     UINT32          First,
  IN     UINT32          Last,
  IN OUT BAD_RAM_STATUS  *Status
  )
{
  EFI_PHYSICAL_ADDRESS  Address;
  UINT64                Pages, Page, Done, New;
  SLOT_RESULT           Result;

  if ((First == 0) && (Last == 0)) {
    return SlotEmpty;
  }

  if (Last == 0) {
    Last = First;
  }

  Pages = (UINT64)Last - First + 1;
  if ((Last < First) || (First < MIN_PAGE) || (Pages > MAX_RANGE) || (mTotalPages + Pages > MAX_TOTAL)) {
    DEBUG ((DEBUG_WARN, "BadRam: rejected 0x%x-0x%x\n", First, Last));
    Status->Rejected++;
    return SlotRejected;
  }

  Address = LShiftU64 (First, 12);
  if (!EFI_ERROR (gBS->AllocatePages (AllocateAddress, EfiUnusableMemory, (UINTN)Pages, &Address))) {
    Done = Pages;
    New  = Pages;
  } else {
    // The whole range was refused: salvage page by page, since some of it may still be free.
    Done = 0;
    New  = 0;
    for (Page = First; Page <= Last; Page++) {
      Address = LShiftU64 (Page, 12);
      if (!EFI_ERROR (gBS->AllocatePages (AllocateAddress, EfiUnusableMemory, 1, &Address))) {
        Done++;
        New++;
      } else if (PageAlreadyMarked (Page)) {
        Done++;  // Protected by an overlapping slot: counts for this slot, not as a new page.
      } else {
        DEBUG ((DEBUG_WARN, "BadRam: page 0x%lx is in use or not RAM\n", Page));
      }
    }
  }

  mTotalPages           += New;
  Status->PagesReserved += New;
  if (Done == Pages) {
    Status->Reserved++;
    Result = SlotReserved;
  } else if (Done > 0) {
    Status->Partial++;
    Result = SlotPartial;
  } else {
    Status->Failed++;
    Result = SlotFailed;
  }

  DEBUG ((DEBUG_INFO, "BadRam: 0x%x-0x%x -> %d (%lu/%lu pages)\n", First, Last, Result, Done, Pages));
  return Result;
}

/** Applies the optional base list stored as a RAW section in flash. **/
STATIC
VOID
ApplyBaseList (
  IN OUT BAD_RAM_STATUS  *Status
  )
{
  VOID          *Data = NULL;
  UINTN         Size  = 0, Index;
  BAD_RAM_BASE  *Base;

  if (EFI_ERROR (GetSectionFromAnyFv (&mBaseFileGuid, EFI_SECTION_RAW, 0, &Data, &Size))) {
    return;
  }

  Base = Data;
  if ((Size >= OFFSET_OF (BAD_RAM_BASE, Range)) && (Base->Magic == BASE_MAGIC) && (Base->Count <= MAX_BASE) &&
      (Size >= OFFSET_OF (BAD_RAM_BASE, Range) + Base->Count * 2 * sizeof (UINT32)))
  {
    for (Index = 0; Index < Base->Count; Index++) {
      Status->Base[Index] = (UINT8)ReserveRange (Base->Range[Index * 2], Base->Range[Index * 2 + 1], Status);
    }
  } else {
    DEBUG ((DEBUG_ERROR, "BadRam: invalid base list ignored\n"));
  }

  FreePool (Data);
}

EFI_STATUS
EFIAPI
BadRamEntry (
  IN EFI_HANDLE        ImageHandle,
  IN EFI_SYSTEM_TABLE  *SystemTable
  )
{
  BAD_RAM_CONFIG  Config;
  BAD_RAM_STATUS  Status;
  UINTN           Size = sizeof (Config), Index;
  UINT32          Attrs;
  EFI_STATUS      Rc;
  EFI_HANDLE      Handle = NULL;
  EFI_HII_HANDLE  Hii;
  CHAR16          Text[96];

  ZeroMem (&Status, sizeof (Status));

  Rc = gRT->GetVariable (L"BadRamConfig", &mVarGuid, &Attrs, &Size, &Config);
  if (EFI_ERROR (Rc) || (Size != sizeof (Config))) {
    // Setup needs the variable to exist; a wrong size can only come from a damaged store.
    ZeroMem (&Config, sizeof (Config));
    Config.Enabled = 1;
    Rc             = gRT->SetVariable (L"BadRamConfig", &mVarGuid, NV_ATTRS, sizeof (Config), &Config);
    DEBUG ((DEBUG_INFO, "BadRam: created default config: %r\n", Rc));
  }

  if (Config.Enabled != 0) {
    ApplyBaseList (&Status);
    for (Index = 0; Index < BAD_RAM_SLOTS; Index++) {
      Status.Slot[Index] = (UINT8)ReserveRange (Config.Start[Index], Config.End[Index], &Status);
    }
  }

  gRT->SetVariable (
         L"BadRamStatus",
         &mVarGuid,
         EFI_VARIABLE_BOOTSERVICE_ACCESS | EFI_VARIABLE_RUNTIME_ACCESS,
         sizeof (Status),
         &Status
         );

  // The reservation above is the job; a failed menu must not undo it, so errors here are not fatal.
  Rc = gBS->InstallMultipleProtocolInterfaces (&Handle, &gEfiDevicePathProtocolGuid, &mDevicePath, NULL);
  if (EFI_ERROR (Rc)) {
    return EFI_SUCCESS;
  }

  Hii = HiiAddPackages (&mFormsetGuid, Handle, BadRamFormBin, BadRamDxeStrings, NULL);
  if (Hii != NULL) {
    UnicodeSPrint (
      Text,
      sizeof (Text),
      L"OK:%d Partial:%d Rejected:%d Failed:%d Pages:%ld",
      Status.Reserved,
      Status.Partial,
      Status.Rejected,
      Status.Failed,
      Status.PagesReserved
      );
    HiiSetString (Hii, STRING_TOKEN (STR_STATUS), Text, NULL);
  }

  return EFI_SUCCESS;
}

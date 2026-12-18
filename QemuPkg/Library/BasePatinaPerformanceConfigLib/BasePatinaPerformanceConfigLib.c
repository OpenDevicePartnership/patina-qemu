/** @file
  Helpers for configuring the Patina Performance component from an EDK II platform.

  Copyright (c) Microsoft Corporation.
  SPDX-License-Identifier: BSD-2-Clause-Patent

**/

#include <Base.h>
#include <Library/PatinaPerformanceConfigLib.h>
#include <Library/PerformanceLib.h>

/**
  Converts an EDK II PcdPerformanceLibraryPropertyMask value to the Patina measurement mask.

  In the EDK II mask, BIT1 to BIT5 disable a core measurement type. In the Patina mask, each bit enables one, and
  the bit positions differ. The EDK II measurement enable bit (BIT0) and the general type bit (BIT6) have no Patina
  equivalent, so the caller decides from BIT0 whether to enable the Patina Performance component at all.

  @param[in]  Edk2Mask  The EDK II performance library property mask.

  @return The Patina measurement mask.
**/
UINT32
EFIAPI
ConvertEdk2MaskToPatina (
  IN UINT8  Edk2Mask
  )
{
  UINT32  PatinaMask;

  PatinaMask = 0;

  if ((Edk2Mask & PERF_CORE_START_IMAGE) == 0) {
    PatinaMask |= PATINA_MEASUREMENT_START_IMAGE;
  }

  if ((Edk2Mask & PERF_CORE_LOAD_IMAGE) == 0) {
    PatinaMask |= PATINA_MEASUREMENT_LOAD_IMAGE;
  }

  if ((Edk2Mask & PERF_CORE_DB_SUPPORT) == 0) {
    PatinaMask |= PATINA_MEASUREMENT_DRIVER_BINDING_SUPPORT;
  }

  if ((Edk2Mask & PERF_CORE_DB_START) == 0) {
    PatinaMask |= PATINA_MEASUREMENT_DRIVER_BINDING_START;
  }

  if ((Edk2Mask & PERF_CORE_DB_STOP) == 0) {
    PatinaMask |= PATINA_MEASUREMENT_DRIVER_BINDING_STOP;
  }

  return PatinaMask;
}

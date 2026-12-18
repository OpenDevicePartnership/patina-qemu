/** @file
  Helpers for configuring the Patina Performance component from an EDK II platform.

  Copyright (c) Microsoft Corporation.
  SPDX-License-Identifier: BSD-2-Clause-Patent

**/

#ifndef PATINA_PERFORMANCE_CONFIG_LIB_H_
#define PATINA_PERFORMANCE_CONFIG_LIB_H_

//
// Measurement bits of the Patina Performance component (patina::performance::Measurement).
// A set bit enables the measurement. These are used in the EnabledMeasurements field of
// PATINA_PERFORMANCE_CONFIG_HOB.
//
#define PATINA_MEASUREMENT_START_IMAGE             BIT0
#define PATINA_MEASUREMENT_LOAD_IMAGE              BIT1
#define PATINA_MEASUREMENT_DRIVER_BINDING_SUPPORT  BIT2
#define PATINA_MEASUREMENT_DRIVER_BINDING_START    BIT3
#define PATINA_MEASUREMENT_DRIVER_BINDING_STOP     BIT4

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
  );

#endif

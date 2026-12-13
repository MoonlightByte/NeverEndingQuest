// Registration points for the two original paintings in their native pixel space.
// These positions can decorate a projected connection, never create one.
export const SIZE = 1254
interface Registration {
  rooms: Record<string, [coordinates: string, x: number, y: number, labelY: number, outline: string]>
  doors: [from: string, to: string, x: number, y: number][]
}

export const paintings = new Map<string, Registration>([
  [
    'SK001',
    {
      rooms: {
        C08: [
          'X1Y0',
          316,
          117,
          111,
          'M167 118L287 79L382 99L462 143L557 171L556 222L506 220L436 197L338 152L260 154L184 186Z',
        ],
        C02: ['X1Y1', 215, 359, 411, 'M86 226H364V486H87Q16 486 29 427L77 387V321Q-2 292 50 237Z'],
        C01: ['X2Y1', 590, 367, 438, 'M425 234H756V491H425Z'],
        C03: ['X3Y1', 979, 357, 417, 'M827 233L915 138H1034L1125 229V484H827Z'],
        C04: ['X1Y2', 223, 707, 775, 'M75 579H373V849H75Z'],
        C06: ['X2Y2', 574, 712, 763, 'M575 566A147 147 0 1 1 574 566Z'],
        C05: ['X3Y2', 978, 717, 777, 'M776 581H1186V850H776Z'],
        C07: ['X3Y3', 977, 1032, 1052, 'M814 917H1144V1138H814Z'],
      },
      doors: [
        ['C02', 'C01', 396, 361],
        ['C01', 'C03', 788, 361],
        ['C02', 'C04', 223, 533],
        ['C03', 'C05', 981, 535],
        ['C04', 'C06', 411, 714],
        ['C06', 'C05', 743, 713],
        ['C05', 'C07', 980, 882],
        ['C08', 'C01', 534, 222],
      ],
    },
  ],
  [
    'TCD001',
    {
      rooms: {
        E01: ['X2Y1', 616, 241, 310, 'M444 76H783V381H444Z'],
        E02: ['X1Y1', 211, 241, 295, 'M61 92H366V379H61Z'],
        E03: ['X3Y1', 1016, 241, 302, 'M858 91H1185V379H858Z'],
        E04: ['X1Y2', 213, 634, 695, 'M58 486H370V778H58Z'],
        E05: ['X3Y2', 1022, 634, 690, 'M861 486H1184V778H861Z'],
        E06: ['X2Y2', 613, 633, 688, 'M442 533L523 451H698L786 533V700L704 777H519L442 700Z'],
        E07: ['X2Y3', 613, 1019, 1082, 'M613 862A157 157 0 1 1 612 862Z'],
      },
      doors: [
        ['E02', 'E01', 403, 235],
        ['E01', 'E03', 819, 235],
        ['E02', 'E04', 218, 435],
        ['E03', 'E05', 1009, 435],
        ['E04', 'E06', 403, 634],
        ['E06', 'E05', 821, 634],
        ['E06', 'E07', 612, 821],
      ],
    },
  ],
])

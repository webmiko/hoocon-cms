/**
 * Legal address, warehouse location, map links, and directions for ООО «Хогон».
 *
 * Canonical source of legal details: backend/config/seller.py.
 */

export interface WarehouseRouteGroup {
  readonly id: "car" | "transit";
  readonly title: string;
  readonly steps: readonly string[];
}

export const WAREHOUSE_COORDS = {
  lat: 55.86629,
  lon: 37.40084,
  label: "55.866290, 37.400840",
} as const;

export const WAREHOUSE_LOCATION = {
  companyName: "ООО «Хогон»",
  legalAddress:
    "143440, Московская область, г. о. Красногорск, пгт Путилково, "
    + "тер. Гринвуд, стр. 7, помещ. 98 (3-й этаж)",
  landmark: "Бизнес-парк «Гринвуд», 69-й км МКАД (внешняя сторона)",
  hours: "Пн–Пт 9:30–17:30 (МСК), сб–вс — выходной",
  phone: "8 800 350-58-98",
  phoneHref: "tel:+78003505898",
  email: "sales@hoocon.ru",
  emailHref: "mailto:sales@hoocon.ru",
  passNotice:
    "На территории бизнес-парка «Гринвуд» действует пропускной режим. "
    + "Перед приездом на склад согласуйте отгрузку и оформите пропуск по телефону.",
  postalAddress: {
    postalCode: "143440",
    addressCountry: "RU",
    addressRegion: "Московская область",
    addressLocality: "г. о. Красногорск, пгт Путилково",
    streetAddress: "тер. Гринвуд, стр. 7, помещ. 98 (3-й этаж)",
  },
  yandexRouteUrl:
    `https://yandex.ru/maps/?rtext=~${WAREHOUSE_COORDS.lat.toFixed(6)}`
    + `%2C${WAREHOUSE_COORDS.lon.toFixed(6)}&rtt=auto`,
  twoGisUrl: "https://2gis.ru/moscow/geo/4504235282972700",
} as const;

export const WAREHOUSE_DIRECTIONS: readonly WarehouseRouteGroup[] = [
  {
    id: "car",
    title: "На автомобиле",
    steps: [
      "Внешняя сторона 69-го км МКАД — съезд в бизнес-парк «Гринвуд» (ориентир — гипермаркет «О’КЕЙ» и Южный КПП), далее по территории до строения 7.",
      "С внутренней стороны МКАД — разворот через развязку на Путилковское или Волоколамское шоссе с выездом на 69-й км внешней стороны МКАД.",
      "Для въезда грузового или легкового транспорта заранее сообщите менеджеру номер автомобиля и время прибытия — оформим пропуск.",
    ],
  },
  {
    id: "transit",
    title: "Общественным транспортом",
    steps: [
      "От м. «Сходненская» — бесплатный автобус «Гринвуд» (последний вагон из центра, из стеклянных дверей дважды налево, остановка напротив ТЦ «Калейдоскоп», ~15 мин в пути).",
      "От м. «Митино» — маршрутка № 892 до остановки «Бизнес-парк Гринвуд» или № 1124 до остановки «Гипермаркет О’КЕЙ» (~150 м до Южного КПП).",
      "От м. «Тушинская» и «Волоколамская» — маршрутка № 326 или автобусы № 26, 26к до остановки «Торговый центр» (~650 м пешком до Южного КПП).",
    ],
  },
];

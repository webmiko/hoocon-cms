import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";

import {
  WAREHOUSE_COORDS,
  WAREHOUSE_DIRECTIONS,
  WAREHOUSE_LOCATION,
} from "../content/warehouseLocation";
import styles from "./WarehouseLocationSection.module.css";

const COPY_FEEDBACK_MS = 2500;

function RouteIcon({ kind }: { kind: "car" | "transit" }) {
  if (kind === "car") {
    return (
      <svg
        className={styles.routeIcon}
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-hidden="true"
        focusable="false"
      >
        <path d="M5 17h14v-5l-2-5H7l-2 5v5Z" />
        <path d="M3 17h18" />
        <circle cx="7.5" cy="17.5" r="1.5" />
        <circle cx="16.5" cy="17.5" r="1.5" />
        <path d="M6.5 12h11" />
      </svg>
    );
  }
  return (
    <svg
      className={styles.routeIcon}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <rect x="5" y="4" width="14" height="14" rx="2.5" />
      <path d="M5 11h14" />
      <path d="M8 18v2" />
      <path d="M16 18v2" />
      <circle cx="8.5" cy="14.5" r="1" />
      <circle cx="15.5" cy="14.5" r="1" />
    </svg>
  );
}

/**
 * Warehouse map, legal address, and driving/transit directions on the home page.
 */
export function WarehouseLocationSection() {
  const [copied, setCopied] = useState(false);
  const resetTimerRef = useRef<number | undefined>(undefined);

  useEffect(() => {
    return () => {
      if (resetTimerRef.current !== undefined) {
        window.clearTimeout(resetTimerRef.current);
      }
    };
  }, []);

  const handleCopyAddress = async () => {
    try {
      await navigator.clipboard.writeText(WAREHOUSE_LOCATION.legalAddress);
      setCopied(true);
      if (resetTimerRef.current !== undefined) {
        window.clearTimeout(resetTimerRef.current);
      }
      resetTimerRef.current = window.setTimeout(() => {
        setCopied(false);
        resetTimerRef.current = undefined;
      }, COPY_FEEDBACK_MS);
    } catch {
      setCopied(false);
    }
  };

  return (
    <section
      className={styles.section}
      aria-labelledby="warehouse-heading"
    >
      <div className={styles.sectionHead}>
        <h2 id="warehouse-heading">Склад и схема проезда</h2>
        <p className={styles.sectionLead}>
          Юридический адрес {WAREHOUSE_LOCATION.companyName} и основной склад
          отгрузки в Московской области — бизнес-парк «Гринвуд» (69-й км МКАД).
        </p>
      </div>

      <div className={styles.layout}>
        <div className={styles.mapCard}>
          <div className={styles.mapFrameWrap}>
            <img
              className={styles.mapImage}
              src="/home/warehouse-map.webp"
              width={1240}
              height={920}
              alt={`Схема проезда до склада ${WAREHOUSE_LOCATION.companyName} в бизнес-парке «Гринвуд»: 69-й км МКАД, внешняя сторона, строение 7`}
              loading="lazy"
              decoding="async"
            />
          </div>

          <div className={styles.mapFooter}>
            <div className={styles.mapMetaRow}>
              <p className={styles.landmark}>{WAREHOUSE_LOCATION.landmark}</p>
              <p className={styles.coords}>
                Координаты: {WAREHOUSE_COORDS.label}
              </p>
            </div>

            <p className={styles.mapCredit}>
              {"Карта: © "}
              <a
                href="https://www.openstreetmap.org/copyright"
                target="_blank"
                rel="noopener noreferrer"
              >
                OpenStreetMap contributors
              </a>
            </p>

            <div className={styles.mapActions}>
              <a
                href={WAREHOUSE_LOCATION.yandexRouteUrl}
                target="_blank"
                rel="noopener noreferrer"
                className={styles.routePrimary}
                data-brand-cta
              >
                Построить маршрут в Яндекс Картах
              </a>
              <a
                href={WAREHOUSE_LOCATION.twoGisUrl}
                target="_blank"
                rel="noopener noreferrer"
                className={styles.routeSecondary}
              >
                Открыть в 2ГИС
              </a>
              <button
                type="button"
                className={
                  copied
                    ? `${styles.copyBtn} ${styles.copyBtnSuccess}`
                    : styles.copyBtn
                }
                onClick={handleCopyAddress}
              >
                {copied ? "Адрес скопирован" : "Скопировать адрес"}
              </button>
              <span className={styles.srStatus} role="status" aria-live="polite">
                {copied ? "Юридический адрес склада скопирован в буфер обмена" : ""}
              </span>
            </div>
          </div>
        </div>

        <div className={styles.infoCard}>
          <div className={styles.addressBlock}>
            <span className={styles.badge}>
              Юридический адрес {WAREHOUSE_LOCATION.companyName}
            </span>
            <dl className={styles.metaList}>
              <div className={styles.metaItem}>
                <dt>Адрес офиса и склада</dt>
                <dd>{WAREHOUSE_LOCATION.legalAddress}</dd>
              </div>
              <div className={styles.metaItem}>
                <dt>Режим работы</dt>
                <dd>{WAREHOUSE_LOCATION.hours}</dd>
              </div>
              <div className={styles.metaItem}>
                <dt>Связь по отгрузке</dt>
                <dd className={styles.contactRow}>
                  <a
                    href={WAREHOUSE_LOCATION.phoneHref}
                    className={styles.contactLink}
                  >
                    {WAREHOUSE_LOCATION.phone}
                  </a>
                  <a
                    href={WAREHOUSE_LOCATION.emailHref}
                    className={styles.contactLink}
                  >
                    {WAREHOUSE_LOCATION.email}
                  </a>
                  <Link to="/kontakty" className={styles.contactLink}>
                    Реквизиты и контакты
                  </Link>
                </dd>
              </div>
            </dl>
          </div>

          <div className={styles.directions}>
            {WAREHOUSE_DIRECTIONS.map((group) => (
              <div key={group.id} className={styles.routeGroup}>
                <h3 className={styles.routeGroupTitle}>
                  <RouteIcon kind={group.id} />
                  <span>{group.title}</span>
                </h3>
                <ul className={styles.routeSteps}>
                  {group.steps.map((step) => (
                    <li key={step}>{step}</li>
                  ))}
                </ul>
              </div>
            ))}
          </div>

          <p className={styles.passNotice}>
            <strong>Пропуск на территорию:</strong>{" "}
            {WAREHOUSE_LOCATION.passNotice}
          </p>
        </div>
      </div>
    </section>
  );
}

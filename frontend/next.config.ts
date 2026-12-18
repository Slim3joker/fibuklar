import type { NextConfig } from "next";

const BACKEND = process.env.BACKEND_URL ?? "http://127.0.0.1:8400";

const nextConfig: NextConfig = {
  // Eigenstaendige Ausgabe: Next.js legt einen fertigen Server samt der
  // tatsaechlich benutzten Abhaengigkeiten ab. Damit enthaelt das
  // Container-Abbild weder Quelltext noch Bauwerkzeuge.
  output: "standalone",

  // Die API wird durch das Frontend hindurchgereicht, statt sie direkt vom
  // Browser aus aufzurufen.
  //
  // Grund: Das Sitzungscookie ist SameSite=strict. Liefe die Oberflaeche auf
  // Port 8401 und die API auf 8400, waeren das aus Sicht des Browsers zwei
  // verschiedene Herkuenfte — das Cookie wuerde bei keinem einzigen Aufruf
  // mitgeschickt, und die Anmeldung koennte gar nicht funktionieren.
  //
  // Die Alternative waere, SameSite auf 'lax' abzuschwaechen und CORS zu
  // oeffnen. Beides waere eine Verschlechterung, nur damit die Entwicklung
  // bequemer ist. Der Umweg ueber rewrites kostet nichts und haelt alles
  // unter einer Herkunft.
  // Die Erfassung „in Alltagssprache" gibt es nicht mehr — gebucht wird mit
  // Konten. Alte Lesezeichen und Links landen in der Buchungsmaske; die
  // Parameter (Beleg, Betrag, Datum) reicht Next dabei durch.
  async redirects() {
    return [{ source: "/erfassen", destination: "/buchen", permanent: false }];
  },

  async rewrites() {
    return [{ source: "/api/:pfad*", destination: `${BACKEND}/api/:pfad*` }];
  },

  // Sicherheitskopfzeilen fuer die ausgelieferten Seiten. Die API setzt ihre
  // eigenen; hier geht es um die Oberflaeche selbst.
  async headers() {
    return [
      {
        source: "/:pfad*",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Referrer-Policy", value: "same-origin" },
          {
            key: "Permissions-Policy",
            value: "geolocation=(), microphone=(), camera=()",
          },
        ],
      },
    ];
  },

  // Keine Angabe der eingesetzten Version nach aussen.
  poweredByHeader: false,
};

export default nextConfig;

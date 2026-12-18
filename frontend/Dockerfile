# Frontend-Abbild fuer FibuKlar
#
# Zwei Stufen: bauen und ausliefern. Das fertige Abbild enthaelt weder den
# Quelltext noch die Bauwerkzeuge — nur was zum Laufen noetig ist.

FROM node:22-slim AS bau
WORKDIR /app

# Erst die Abhaengigkeiten: bleibt package-lock.json gleich, wird diese
# Schicht beim naechsten Bau wiederverwendet.
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund

COPY . .

# Die Ziel-Adresse des Backends muss beim BAUEN feststehen.
# Next.js wertet next.config.ts zur Bauzeit aus und schreibt die Weiterleitungen
# fest in die eigenstaendige Ausgabe — eine spaeter gesetzte Umgebungsvariable
# wird nicht mehr gelesen. Genau daran ist der erste Deploy-Versuch gescheitert:
# ohne dieses Argument landete der Standardwert 127.0.0.1:8400 im Abbild, und
# dort lauscht innerhalb des Containers niemand.
#
# Der Standardwert ist der Dienstname im Docker-Netz und stimmt damit auf jedem
# Wirt, auf dem beide Container zusammen laufen.
ARG BACKEND_URL=http://fibuklar-backend:8400
ENV BACKEND_URL=${BACKEND_URL}

# Telemetrie auch beim Bauen aus — sonst meldet der Bauvorgang Daten an Vercel.
ENV NEXT_TELEMETRY_DISABLED=1
RUN npm run build


FROM node:22-slim AS betrieb
WORKDIR /app

ENV NODE_ENV=production
ENV NEXT_TELEMETRY_DISABLED=1

RUN useradd --create-home --uid 10001 fibuklar

# Die eigenstaendige Ausgabe von Next.js bringt nur die tatsaechlich
# verwendeten Teile von node_modules mit.
COPY --from=bau --chown=fibuklar:fibuklar /app/.next/standalone ./
COPY --from=bau --chown=fibuklar:fibuklar /app/.next/static ./.next/static
COPY --from=bau --chown=fibuklar:fibuklar /app/public ./public

USER fibuklar

EXPOSE 8401
ENV PORT=8401
ENV HOSTNAME=0.0.0.0

CMD ["node", "server.js"]

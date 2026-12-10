# Änderungen

Jede Version hat eine Nummer MAJOR.MINOR.PATCH: grosse Umstellung · neue Funktion · Fehlerbehebung.
Das Dashboard zeigt bei einem Update die Einträge, die neuer sind als deine installierte Version.

## 1.3.0 – 10.12.2026
- Neuer Bereich „Was macht der Bot gerade?“: pro Coin die Kauf- und Verkaufsbedingungen mit aktuellen Werten, Countdown bis zur nächsten Entscheidung und die letzte Entscheidung mit Begründung
- Jede 4-Stunden-Prüfung erscheint im Aktivitäts-Log, auch wenn nichts gekauft wird
- Coins direkt im Dashboard auswählen (ohne .env und ohne Neustart), mit Warnungen bei zu kleinem Budget oder Altcoins
- Updates per Knopfdruck im Dashboard, mit automatischer Rückkehr zur alten Version, falls die neue nicht startet
- Versionsnummern und dieses Änderungsprotokoll

## 1.2.0 – 10.12.2026
- Dashboard neu gestaltet und auf Deutsch
- Anmeldung bleibt pro Gerät ein Jahr gespeichert
- App-Icon für Browser und Handy-Home-Bildschirm
- Diagramm mit Zeitraum-Auswahl, gut lesbar auf dem Handy
- Binance-Verbindung, Guthaben und Marktsignal im Dashboard

## 1.1.0 – 09.12.2026
- Docker-Setup und Anleitung für die Synology (Container Manager)
- Bot wartet beim Start, bis Binance erreichbar ist, statt abzustürzen

## 1.0.0 – 09.12.2026
- Erste Version: Trendfolge-Strategie (EMA 20/50/200, 4h), Stop-Loss direkt bei Binance, Risiko-Limits, Notstopp, Dashboard, Backtest

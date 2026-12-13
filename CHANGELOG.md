# Änderungen

Jede Version hat eine Nummer MAJOR.MINOR.PATCH: grosse Umstellung · neue Funktion · Fehlerbehebung.
Das Dashboard zeigt bei einem Update die Einträge, die neuer sind als deine installierte Version.

## 2.6.0 – 13.12.2026
- Sicherer Login: Das Cookie auf deinem Handy enthält nicht mehr das Passwort, sondern einen zufälligen Schlüssel. Nach 5 falschen Versuchen ist die Anmeldung von diesem Gerät 15 Minuten gesperrt. Abmelden macht den Schlüssel ungültig, ein neues Passwort in der .env meldet alle Geräte ab. Bisherige Anmeldungen bleiben gültig
- Neu: Hängt der Bot länger als 10 Minuten, startet er sich selbst neu. Im Container Manager zeigt der Container dann „unhealthy“
- Optional: Mit HEALTHCHECK_URL in der .env meldet sich der Bot regelmässig bei healthchecks.io, das dich bei Ausfall benachrichtigt (nicht eingerichtet)
- Dashboard lädt sparsamer: Trades und Ereignisse nur, wenn es Neues gibt, den Verlauf einmal pro Minute, und gar nichts, solange die App im Hintergrund ist. Kurse werden 10 Sekunden zwischengespeichert
- Datenbank im WAL-Modus (robuster bei gleichzeitigem Lesen und Schreiben). Kontostand-Werte älter als 7 Tage werden auf einen pro Stunde reduziert, damit die Datenbank klein bleibt
- App-Icon für Android (maskable), Manifest ergänzt. Offline-Hinweis „Bot nicht erreichbar, letzter Stand …“ ist vorbereitet, funktioniert aber erst mit HTTPS
- Feste Paketversionen für den Docker-Build (constraints.txt), Test-Pakete getrennt (requirements-dev.txt). Das Update lädt dafür keine neuen Pakete herunter
- Backtest ehrlicher: bildet jetzt den −15 %-Stopp nach wie der echte Bot, kann Stops auf 1h-Kerzen prüfen, und hat einen Out-of-Sample-Test. Die Tabellen im README sind neu gerechnet und beschriftet

## 2.5.2 – 13.12.2026
- Behoben: Geht bei einem Spot-Kauf die Antwort von Binance verloren (Zeitüberschreitung, Verbindung weg), fragt der Bot jetzt bei Binance nach, ob gekauft wurde. Wurde gekauft, übernimmt er die Coins und setzt sofort den Stop-Loss. Bisher konnten solche Coins ohne Stop-Loss liegen bleiben
- Behoben: Schlägt die Aktion zu einer neuen Kerze fehl (z. B. ein kurzer Binance-Fehler beim Kauf), versucht der Bot es im nächsten Durchlauf nochmals. Bisher ging das Signal dieser Kerze verloren. Nach 5 Fehlversuchen wartet er auf die nächste Kerze
- Behoben: Löst der Stop-Loss genau dann aus, wenn der Bot ihn nachziehen will, wird der Verkauf jetzt normal verbucht. Bisher konnte ein neuer Stop für schon verkaufte Coins entstehen und der Gewinn oder Verlust fehlte in der Liste
- Behoben: Verkauft ein Spot-Stop-Loss nur einen Teil (Kurs fällt durch das Limit), verkauft der Bot den Rest sofort zum Marktpreis. Wurde die Stop-Order nach einem Teilverkauf abgebrochen, sichert er den Rest mit einem neuen Stop-Loss ab. Der verkaufte Teil wird verbucht
- Behoben: Geht bei einem Verkauf die Antwort verloren, prüft der Bot zuerst bei Binance, ob schon verkauft wurde, statt nochmals zu verkaufen. So werden nie eigene Coins ausserhalb des Bots mitverkauft
- Behoben: Ein Fehler bei einem Coin hält die Prüfung der anderen Coins nicht mehr auf
- Notstopp schliesst auch einen Kauf, dessen Antwort noch aussteht, sobald Binance ihn bestätigt

## 2.5.1 – 13.12.2026
- Geändert: Der Verlauf auf der Übersicht zeigt beim Öffnen jetzt die letzten 4 Stunden (eine Kerze) statt „Alles“

## 2.5.0 – 13.12.2026
- Behoben: Der Verlauf auf der Übersicht zeigte bei 24 Std, 7 Tage, 30 Tage und Alles immer nur etwa den letzten Tag. Der Bot speichert alle 30 Sekunden einen Wert, und das Dashboard holte nur die neuesten 5000 davon. Jetzt kommt immer der ganze gewählte Zeitraum
- Neu: Zeiträume 4h, 8h und 12h. 4h entspricht genau einer Kerze
- Gestrichelte Linien im Diagramm zeigen bei kurzen Zeiträumen, wo eine neue 4h-Kerze beginnt
- Die Zeitachse zeigt bei längeren Zeiträumen das Datum, bei kurzen die Uhrzeit, und die Beschriftung liegt auf runden Zeiten
- Gibt es noch weniger Verlauf als der Zeitraum, ist der Teil ohne Daten schraffiert, und darunter steht, seit wann der Bot aufzeichnet
- Über dem Diagramm steht, wie viel der Kontostand im gewählten Zeitraum gewonnen oder verloren hat

## 2.4.0 – 13.12.2026
- Neu: Einstellung „Gewinn beiseitelegen“ pro Bereich (Spot und Futures getrennt). Von jedem Trade mit Gewinn wird der eingestellte Anteil beiseitegelegt. Er bleibt im Wallet, der Bot handelt aber nicht mehr damit. Der Rest bleibt zum Weiterhandeln
- Beispiel mit 60 %: Topf 25 USDT, ein Trade bringt 10 USDT Gewinn. 6 USDT werden beiseitegelegt, der Topf wächst auf 29 USDT
- Geändert: Mit festem „Kapital für den Bot“ wächst dieser Topf jetzt mit den Gewinnen, die weiter gehandelt werden, und Verluste gehen davon ab. Bisher blieb der Betrag immer gleich. Wenn du das Kapital von Hand änderst (auch in der .env), gilt der neue Betrag als Topf. „Kapital für den Bot“ ist damit kein fester Deckel mehr, sondern der Startbetrag des Topfs
- Unter Einstellungen steht, wie viel bisher beiseitegelegt wurde. Willst du es abziehen, tippst du zuerst auf „Freigeben“ und ziehst es dann in der Binance-App ab. Danach macht der Bereich 30 Minuten lang keine neuen Trades, und das Abziehen zählt nicht als Verlust
- Übersicht und Wallet zeigen den aktuellen Topf und den beiseitegelegten Betrag
- Beiseitegelegtes Geld zählt nicht als Verlust: Tageslimit und „Max. Rückgang“ lösen dadurch nicht aus
- Standard ist 0 %, also wie bisher: aller Gewinn wird weiter gehandelt

## 2.3.0 – 13.12.2026
- Neu: Menüpunkt „Scanner“ mit allen USDT-Coins bei Binance (auch kleine wie SHIB, PEPE oder XLM und Coins, die es nur als Futures gibt), geprüft mit den Regeln deines Bots
- Pro Coin: Kurs, Veränderung 24 Std und 7 Tage, Handelsvolumen, Trend (über oder unter EMA200), Abstand EMA20 zu EMA50 und ob er schrumpft
- Klare Einordnung je Ansicht Spot (nur Long) oder Futures (Long + Short): Signal frisch, Signal nah, wartet auf Signal, Trend läuft schon, kein Aufwärtstrend
- Filter (frisch, nah, Aufwärts-/Abwärtstrend, meine Coins), Suche und Sortierung nach Volumen, Nähe zum Signal oder Kursveränderung
- Ein Tipp auf einen Coin zeigt Details: Kurs für die Kreuzung, übliche Wartezeit, Schwankung, letzte Signale, ob es ihn als Futures gibt und wie gross die kleinste Futures-Order ist (mit Hinweis, wenn sie für dein Futures-Kapital zu gross ist)
- „Zu Spot/Futures hinzufügen“ merkt den Coin unter Einstellungen vor. Gespeichert wird erst, wenn du dort auf Speichern tippst
- Der Scan läuft automatisch kurz nach jeder 4-Stunden-Kerze und dauert ein paar Minuten. Er nutzt nur öffentliche Kursdaten, ohne API-Schlüssel, und ändert nichts am Handeln des Bots
- Nur Anzeige und keine Kaufempfehlung: Signale aus der Vergangenheit sagen nichts Sicheres über die Zukunft

## 2.2.0 – 13.12.2026
- Neu: Unter „Märkte“ zeigt jeder Coin, wie nah die nächste EMA-Kreuzung ist: Abstand EMA20 zu EMA50 in %, ob er schrumpft oder wächst, und eine kleine Linie mit dem Verlauf der letzten 7 Tage
- Hochrechnung „bei gleichem Tempo in ca. …“ plus, wie lange es in so einer Lage früher wirklich gedauert hat (gemessen an 6 Coins von 2021 bis 2026). Die einfache Hochrechnung ist meist zu optimistisch, deshalb stehen beide Zahlen da
- Der Kurs, bei dem die Kreuzung schon mit der nächsten Kerze käme
- Ob die nächste Kreuzung überhaupt ein Trade wäre: Der EMA200-Trendfilter wird geprüft, und im Spot wird gesagt, dass eine Kreuzung nach unten kein Kauf ist
- Pro Coin die letzten rund 2 Jahre: wie viele Signale es gab, wie oft im Schnitt, übliche und längste Pause, und wie die aktuelle Wartezeit im Vergleich dasteht
- In der Übersicht steht bei jedem Coin die geschätzte Zeit bis zur nächsten Kreuzung
- Alles sind Schätzungen aus der Vergangenheit, keine Vorhersage. Die Strategie und das Handeln des Bots bleiben unverändert

## 2.1.1 – 10.12.2026
- Behoben: Kopfzeile und Menü in der iPhone-App waren immer noch unscharf. Beide haben jetzt einen festen dunklen Hintergrund ohne Weichzeichner
- Die Seite wird nach einem Update nicht mehr aus dem Zwischenspeicher des iPhones geladen, sondern immer frisch vom Bot

## 2.1.0 – 10.12.2026
- Neu: Unter „Märkte“ hat jeder Coin ein Kerzendiagramm (4-Stunden-Kerzen der letzten rund 25 Tage, auf dem Handy rund 15 Tage)
- Im Diagramm: die Linien EMA20, EMA50 und EMA200, auf die der Bot schaut, Kreise bei frischen Kauf-/Short-Signalen und Dreiecke/Rauten bei den eigenen Ein- und Ausstiegen des Bots
- Bei einer offenen Position zeigen gestrichelte Linien den Einstiegspreis und den aktuellen Stop-Loss
- Mit der Maus oder dem Finger über eine Kerze fahren zeigt Datum, Kurse und Linienwerte dieser Kerze
- Die Kerzen werden alle 5 Minuten neu geladen
- Behoben: In der iPhone-App (Home-Bildschirm) wirkten Kopfzeile und Menü unten unscharf. Der Weichzeichner liegt jetzt nur noch hinter den Knöpfen statt auf ihnen

## 2.0.3 – 10.12.2026
- Neue Symbole im Menü und bei den Coin-Signalen (Lucide-Icons statt Emojis), auf jedem Gerät gleich scharf
- Handy: Die Kopfzeile mit Pausieren und Notstopp passt wieder in eine Zeile
- Neu: Nach „Update installieren“ zeigt ein Fenster jeden Schritt (Herunterladen, Prüfen, Installieren, Neustart) und lädt die Seite danach von selbst neu
- Behoben: Eine alte Fehlermeldung konnte die Fortschrittsanzeige sofort beenden, deshalb war während des Updates nichts zu sehen
- Gleiche Binance-Fehler werden nur noch alle 10 Minuten ins Log geschrieben statt alle 30 Sekunden. Bei „Invalid API-key, IP, or permissions“ im Futures-Bereich steht dabei ein Hinweis, was zu prüfen ist

## 2.0.2 – 10.12.2026
- Behoben: Die Fehlermeldung des alten, gescheiterten Updates blieb im Dashboard stehen, obwohl die neueste Version läuft. Meldungen einer älteren Version verschwinden jetzt beim Start
- Update-Meldungen lassen sich mit „Ausblenden“ wegklicken

## 2.0.1 – 10.12.2026
- Behoben: Das Update per Knopfdruck scheiterte auf der Synology mit „Permission denied“, weil der Bot die Programmdateien im Container nicht überschreiben darf
- Updates werden jetzt im Daten-Ordner des Bots gespeichert (dort, wo auch die Datenbank liegt). Die Programmdateien bleiben unberührt
- Startet eine neue Version nicht, kommt automatisch die vorherige zurück. Ein Neustart des Containers kurz nach einem Update zählt nicht mehr als Fehlstart

## 2.0.0 – 10.12.2026
- Neu: Spot und Futures laufen gleichzeitig als zwei getrennte Bereiche. Jeder hat eigene Coins, eigenes Kapital, eigene Einstellungen und einen eigenen Ein/Aus-Schalter
- Ein Coin kann nur in einem Bereich sein, damit der Bot nie doppelt oder gegen sich selbst wettet (z. B. BTC und ETH im Spot, SOL und ADA in Futures)
- Kapital pro Bereich im Dashboard einstellbar, z. B. 50 USDT für Futures, auch wenn mehr im Wallet liegt
- Neues Dashboard mit Seiten: Übersicht, Märkte, Wallet, Einstellungen (mit Updates) und Bot & Log. Auf dem Handy als Leiste unten
- Jede Einstellung ist erklärt, mit Beispielen in USDT für dein Konto, und eine Vorschau zeigt, wie gross der nächste Trade wäre und ob Binance ihn annimmt
- Warnungen bei zu kleinem Kapital für das Binance-Minimum, bei Altcoins und wenn ein einziger Verlust schon eine Notbremse auslöst
- Deine bisherigen Futures-Positionen, Trades und Einstellungen werden beim Update automatisch in den neuen Futures-Bereich übernommen. Der Spot-Bereich startet ausgeschaltet
- Tageslimit und Max. Rückgang gelten jetzt pro Bereich. Pausieren und Notstopp wirken auf beide

## 1.5.1 – 10.12.2026
- Behoben: Das Update per Knopfdruck brach auf der Synology mit „File exists: '/app/dashboard'“ ab. Ordner werden jetzt Datei für Datei überschrieben statt gelöscht
- Schlägt das Kopieren mittendrin fehl, stellt das Update die alten Dateien sofort wieder her

## 1.5.0 – 10.12.2026
- Neuer Bereich „Einstellungen“ im Dashboard: Spot oder Futures, Hebel, Short erlaubt und alle Risiko-Limits direkt umschalten, ohne .env und ohne Neustart
- Umschalten zwischen Spot und Futures geht nur, wenn keine Position offen ist. Danach starten Tageslimit und Höchststand neu
- Warnungen, wenn ein Verlust schon das Tageslimit auslöst oder der Bot nach wenigen Verlusten pausieren würde
- „Werte aus .env“ stellt die ursprünglichen Einstellungen wieder her

## 1.4.0 – 10.12.2026
- Neu: Futures-Modus (USDⓈ-M) mit Long **und** Short. Short-Regel ist das Spiegelbild: Kurs unter EMA200 und EMA20 kreuzt unter EMA50
- Einstellungen in der .env: MARKET=futures, LEVERAGE (1 bis 5), ALLOW_SHORT. Ohne diese Zeilen bleibt alles wie bisher (Spot, nur Long)
- Futures-Stop-Loss als Stop-Market-Order direkt bei Binance: schliesst die Position auch bei einem schnellen Absturz
- Isolierte Margin und One-Way-Modus werden automatisch eingestellt
- Dashboard zeigt Long/Short, Hebel, Futures-Wallet und die Short-Bedingungen pro Coin
- Mehr Sicherheit, auch für Spot: Fällt der Kurs mehr als 1 % unter einen Stop-Loss, der nicht ausgelöst hat, verkauft der Bot sofort zum Marktpreis. Lässt sich ein Stop-Loss nicht setzen, wird die Position sofort geschlossen
- Backtest kann Futures mit Short, Hebel, Gebühren und Funding rechnen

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

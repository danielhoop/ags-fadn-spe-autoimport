# Grobkonzept für puren SpE-Import

Dieses Dokument beschreibt das ursprüngliche Grobkonzept. Die aktuelle
Implementierung und das Verhalten bei Modellantworten und Wiederholungen sind
in `README.md` und `doc/task007-validation.md` dokumentiert.
- Prozess hat zur Verfügung:
  - Eine Liste mit 1 Mapping pro Fremd-Buchhaltungssoftware mit
  - Zuordnung [Software-Konto] à [ZA-BH Merkmal]
- SAIMo stellt für Benutzer eine Upload-Möglichkeit zur Verfügung und leitet an spezialisierten Endpoint weiter.
- Endpoint nimmt 1 oder mehrere PDFs oder Bilder (in bestimmter Reihenfolge) entgegen.
- OCR-Prozess (unter Nutzung von Docling) macht Text daraus

- Extraktion & Konten -> Merkmal Zuordnung
  Entweder duch ein LLM oder mittels ausprogrammiertem Applikations-Code & Heuristics
  - Findet Buchhaltungsprogramm auf Basis des Dokumentinhalts heraus
  - Nimmt passendes [Software-Konto] à [ZA-BH Merkmal] Mapping zur Hand
  - Erstellt JSON mit Tupeln: [Merkmal] à [Wert]

- Endpoint prüft JSON-Validität, verlangt Korrektur, falls Parsing nicht erfolgreich & retourniert an SAIMo.

 

-- Auto-generated seed file. Deterministic and re-runnable.
BEGIN;
DELETE FROM public.funding_programs WHERE dataset = 'default';
INSERT INTO public.funding_programs (name, organization, url, description, code, dataset, group_id, language, source_meta, hidden)
VALUES
  ('Nachbarschaftsfonds Grünes Quartier', 'Musterstiftung für Nachbarschaft (fiktiv)', 'https://example.org/gruenes-quartier', 'Gefördert werden Vorhaben, bei denen Nachbarinnen und Nachbarn gemeinsam Gemeinschaftsgärten, Hochbeete, Baumscheiben oder Blühflächen anlegen. Ziel ist es, Begegnung im Quartier zu ermöglichen und das Stadtklima zu verbessern.

Der Nachbarschaftsfonds fördert kleine, öffentlich zugängliche Projekte, die Grünflächen im Wohnumfeld anlegen oder pflegen, mit bis zu 3.000 €.

Geografischer Bereich: Landeshauptstadt München. Maximale Fördersumme: 3,000 EUR. Minimale Fördersumme: 500 EUR. Maximale Projektdauer: 12 Monate. Förderbedingungen: Die geförderte Fläche muss öffentlich zugänglich sein; Mindestens drei Haushalte müssen sich am Projekt beteiligen.', $py$$py$, 'default', NULL, NULL, NULL, false),
  ('Digitale Teilhabe im Alter', 'Beispiel-Stiftung Generationen (fiktiv)', 'https://example.org/digitale-teilhabe', 'Gefördert werden Schulungen, Sprechstunden und Lernpatenschaften, in denen Menschen ab 65 Jahren digitale Kompetenzen erwerben. Besonders erwünscht sind generationenübergreifende Formate, etwa mit Schülerinnen und Schülern als Lernbegleitung.

Das Programm unterstützt Angebote, die älteren Menschen den Umgang mit digitalen Geräten und Diensten näherbringen.

Geografischer Bereich: Deutschland. Maximale Fördersumme: 15,000 EUR. Minimale Fördersumme: 2,000 EUR. Maximale Projektdauer: 24 Monate. Förderbedingungen: Das Angebot muss für die Teilnehmenden kostenfrei sein; Rückwirkende Förderung ist ausgeschlossen.', $py$$py$, 'default', NULL, NULL, NULL, false),
  ('Kulturimpulse im ländlichen Raum', 'Kulturfonds Musterland (fiktiv)', 'https://example.org/kulturimpulse', 'Unterstützt werden Theater-, Musik-, Literatur- und Kunstprojekte, die kulturelles Leben in kleinen Gemeinden stärken und neue Publikumsgruppen erreichen. Kooperationen zwischen Vereinen, Schulen und Kulturschaffenden sind ausdrücklich erwünscht.

Förderung von Kulturprojekten in Gemeinden mit weniger als 20.000 Einwohnerinnen und Einwohnern.

Geografischer Bereich: Bayern. Maximale Fördersumme: 10,000 EUR. Maximale Projektdauer: 18 Monate. Förderbedingungen: Das Projekt muss in einer Gemeinde mit weniger als 20.000 Einwohnerinnen und Einwohnern stattfinden; Eine Veranstaltung muss öffentlich zugänglich sein.', $py$$py$, 'default', NULL, NULL, NULL, false),
  ('Klimaschutz im Verein', 'Musterstiftung Umwelt & Zukunft (fiktiv)', 'https://example.org/klimaschutz-verein', 'Gefördert werden Energieberatungen, kleinere Investitionen in Vereinsheimen (z. B. LED-Beleuchtung, Dämmung, Photovoltaik-Balkonkraftwerke) sowie Bildungsangebote zum Klimaschutz für Vereinsmitglieder.

Zuschüsse für Vereine, die ihren Energieverbrauch senken oder ihre Mitglieder für Klimaschutz sensibilisieren.

Geografischer Bereich: Oberfranken. Maximale Fördersumme: 20,000 EUR. Minimale Fördersumme: 1,000 EUR. Maximale Projektdauer: 12 Monate. Förderbedingungen: Antragsteller muss ein eingetragener Verein sein; Investitionen müssen vor Projektbeginn beantragt werden.', $py$$py$, 'default', NULL, NULL, NULL, false),
  ('Jugend gestaltet Demokratie', 'Beispielfonds Demokratie (fiktiv)', 'https://example.org/jugend-demokratie', 'Gefördert werden Projekte, in denen junge Menschen zwischen 14 und 27 Jahren Beteiligung erproben: Jugendparlamente, Podcasts, Ausstellungen, Aktionen gegen Diskriminierung oder Planspiele zur Kommunalpolitik.

Kleinförderung für Projekte, die von Jugendlichen selbst geplant und umgesetzt werden.

Geografischer Bereich: Deutschland. Maximale Fördersumme: 2,500 EUR. Maximale Projektdauer: 6 Monate. Förderbedingungen: Das Projektteam besteht überwiegend aus Personen zwischen 14 und 27 Jahren; Eine volljährige Ansprechperson muss benannt werden.', $py$$py$, 'default', NULL, NULL, NULL, false),
  ('Inklusive Sportangebote', 'Musterstiftung Bewegung für alle (fiktiv)', 'https://example.org/inklusiver-sport', 'Unterstützt werden der Aufbau neuer inklusiver Trainingsgruppen, die Qualifizierung von Übungsleitungen sowie barrierearme Ausstattung. Ziel ist eine dauerhafte, gemeinsame Sportpraxis im Verein.

Förderung von Sportangeboten, in denen Menschen mit und ohne Behinderung gemeinsam trainieren.

Geografischer Bereich: Mittelfranken. Maximale Fördersumme: 8,000 EUR. Minimale Fördersumme: 1,500 EUR. Maximale Projektdauer: 24 Monate. Förderbedingungen: Das Angebot muss mindestens einmal pro Woche stattfinden; Mindestens eine Übungsleitung muss eine Qualifikation im Behindertensport nachweisen.', $py$$py$, 'default', NULL, NULL, NULL, false),
  ('Reparieren statt Wegwerfen', 'Beispiel-Umweltfonds (fiktiv)', 'https://example.org/repair-cafe', 'Gefördert werden Werkzeug, Raummiete und Öffentlichkeitsarbeit für neue Repair-Cafés, Fahrradwerkstätten und Nähtreffs, in denen Ehrenamtliche gemeinsam mit Besucherinnen und Besuchern Gegenstände reparieren.

Startförderung für Repair-Cafés und offene Werkstätten.

Geografischer Bereich: Deutschland. Maximale Fördersumme: 4,000 EUR. Maximale Projektdauer: 12 Monate. Förderbedingungen: Das Angebot muss unentgeltlich sein; Es muss sich um eine Neugründung handeln (jünger als 12 Monate).', $py$$py$, 'default', NULL, NULL, NULL, false),
  ('Forschungstransfer Bürgerwissenschaft', 'Musterstiftung Wissenschaft & Gesellschaft (fiktiv)', 'https://example.org/citizen-science', 'Gefördert werden Projekte, in denen Ehrenamtliche Daten erheben, auswerten oder Forschungsfragen mitentwickeln, z. B. zu Artenvielfalt, Luftqualität oder Regionalgeschichte. Die Ergebnisse sollen offen veröffentlicht werden.

Förderung von Citizen-Science-Projekten, in denen Forschungseinrichtungen mit Bürgerinnen und Bürgern zusammenarbeiten.

Geografischer Bereich: Europäische Union. Maximale Fördersumme: 50,000 EUR. Minimale Fördersumme: 10,000 EUR. Maximale Projektdauer: 36 Monate. Förderbedingungen: Mindestens ein Projektpartner muss eine Forschungseinrichtung sein; Ergebnisse und Daten müssen unter einer offenen Lizenz veröffentlicht werden.', $py$$py$, 'default', NULL, NULL, NULL, false),
  ('Lesepatenschaften', 'Beispiel-Bildungsstiftung (fiktiv)', 'https://example.org/lesepaten', 'Gefördert werden die Gewinnung, Schulung und Begleitung ehrenamtlicher Lesepatinnen und Lesepaten sowie Bücher und Materialien. Ziel ist die Leseförderung von Kindern mit besonderem Unterstützungsbedarf.

Unterstützung für Lesepatenprogramme an Grundschulen und Kitas.

Geografischer Bereich: Bayern. Maximale Fördersumme: 6,000 EUR. Maximale Projektdauer: 12 Monate. Förderbedingungen: Eine Kooperationsvereinbarung mit mindestens einer Schule oder Kita ist erforderlich.', $py$$py$, 'default', NULL, NULL, NULL, false),
  ('Soziale Innovationen in Unternehmen', 'Musterfonds Wirtschaft & Gemeinwohl (fiktiv)', 'https://example.org/soziale-innovation', 'Gefördert werden Pilotprojekte, die ein gesellschaftliches Problem unternehmerisch lösen, etwa Inklusion am Arbeitsmarkt, nachhaltige Mobilität oder Nahversorgung im ländlichen Raum.

Zuschüsse für kleine Unternehmen und Sozialunternehmen, die ein Angebot mit messbarer sozialer Wirkung entwickeln.

Geografischer Bereich: Deutschland. Maximale Fördersumme: 30,000 EUR. Minimale Fördersumme: 5,000 EUR. Maximale Projektdauer: 18 Monate. Förderbedingungen: Das Unternehmen hat weniger als 50 Beschäftigte; Die soziale Wirkung muss mit mindestens einem Indikator gemessen werden.', $py$$py$, 'default', NULL, NULL, NULL, false)
ON CONFLICT DO NOTHING;
INSERT INTO public.funding_program_revisions (program_id, description, origin, notes, created_by)
SELECT p.id, p.description, 'baseline', 'Ausgangsversion — Stand beim Seeding.', 'seed'
FROM public.funding_programs p
WHERE p.dataset = 'default' AND p.description IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM public.funding_program_revisions r WHERE r.program_id = p.id);
DO $verify$
DECLARE n int;
BEGIN
  SELECT count(*) INTO n FROM public.funding_programs WHERE dataset = 'default';
  IF n <> 10 THEN
    RAISE EXCEPTION 'seed verification failed for dataset default: expected 10 row(s), found %', n;
  END IF;
  RAISE NOTICE 'seed verified: % row(s) in dataset default', n;
END
$verify$;
COMMIT;

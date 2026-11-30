# Copilot Studio: opsætning og måling af credit-forbrug

Copilot Studio afregner med faste satser pr. hændelse (ca. 2 credits for et generativt svar og ca. 5 credits pr. tool-kald) og, for premium- og reasoning-modeller, også pr. token. Den største faktor er derfor **modelvalget**, dernæst antallet af tool-kald og størrelsen af tool-svarene. Se [cost-analysis/thoughts.MD](../cost-analysis/thoughts.MD) for målinger og overslag.

## Modelvalg

Vælg en fast model i agentens indstillinger, ikke `Auto`. `Auto` kan sende beskeder til en token-afregnet premium- eller reasoning-model, så prisen bliver høj og uforudsigelig.

Målt på samme spørgsmål med ét tool-kald:

| Model | Credits |
|---|---|
| Auto | 13,1 |
| ChatGPT 6 Luna | 5 |

Under `Auto` kostede selv en besked uden tool-kald ("Okay, tak for hjælpen") 0,5 credit. Kontrollér svarkvaliteten med testsættet herunder, før en billigere model tages i brug.

## Efter deploy af nye tool-parametre

1. Åbn agenten i Copilot Studio, og opdatér MCP-serverens tool-liste, så de nye parametre (`include`, `response_language` m.fl.) bliver hentet.
2. Tilføj teksten herunder til agentens instruktioner, og fjern eventuelle linjer, der beder agenten kalde `get_course` for at "verificere" kurser fundet med `search_courses`. De giver et ekstra kald pr. kursus uden nye data.

## Agent-instruktioner

Indsæt i agentens **Instructions**:

```text
Tool usage (each tool call has a cost, so aim for one call per question):
- Answer from data that earlier tool results in this conversation already contain. Do not call a tool again for the same data.
- When a question concerns prerequisites, exam, evaluation, learning objectives or course content, pass the needed fields in `include` on search_courses, get_new_courses, get_study_plan or get_specializations. Do not call get_courses afterwards for those fields.
- Use the filters (q, level, ects, period, department, language) directly instead of fetching broad results and filtering them yourself.
- Use get_courses only for specific known course numbers whose details are not already available, and request all of them in one call.
- If a tool returns `suggestions` or `available_specializations`, pick one only if it clearly matches the user's request; otherwise ask the user.
```

## Testsæt til måling

Kør de samme spørgsmål før og efter hver ændring. Notér for hvert spørgsmål den valgte model, antal tool-kald (aktivitetskortet), credits og om svaret er korrekt og fyldestgørende. Skift kun én ting ad gangen (model, instruktion eller server), så effekten kan aflæses.

| # | Spørgsmål | Forventet antal kald |
|---|---|---|
| 1 | Hvilke kurser om machine learning kræver ingen forudsætninger? | 1 |
| 2 | Which deep learning courses are taught in English in the autumn? | 1 |
| 3 | Hvilke nye kurser er der i 2026-2027, og hvordan eksamineres de? | 1 |
| 4 | Are there any new 5 ECTS MSc courses about sustainability this year? | 1 |
| 5 | Hvad er forudsætningerne for de obligatoriske kurser på Softwareteknologi? | 1 |
| 6 | What does the study plan for the BSc in Software Technology look like? | 1 |
| 7 | Hvilke specialiseringer findes der på Computer Science and Engineering? | 1 |
| 8 | What are the exam forms in the Artificial Intelligence and Algorithms specialization? | 1 |
| 9 | Fortæl mig om kursus 02450. | 1 |
| 10 | Compare 02450, 02456 and 02461 in terms of workload and exam. | 1 |
| 11 | Hvilke kurser udbyder DTU Compute om kryptografi? | 1 |
| 12 | List all courses about wind energy. | 1 eller flere (fuld liste) |
| 13 | Hvad lærer man i 02105? (opfølgning: "og hvad kræver det?") | 1 + 0 |
| 14 | Hvilke 7,5 ECTS kandidatkurser handler om robotteknologi? | 1 |
| 15 | Hvad er læringsmålene for de obligatoriske kurser på Bioteknologi (kandidat)? | 1 |

Spørgsmål 13 tester, om agenten genbruger det første svar i stedet for at kalde igen.

## Serverlog

MCP-serveren logger én linje pr. tool-kald:

```text
mcp_tool_call tool=search_courses arguments=academic_year,include,q,search_language include=prerequisites is_error=False response_chars=5123 duration_ms=84
```

Loggen indeholder kun argumentnavne og `include`-felter, aldrig brugerens tekst. Brug den sammen med Copilot Studios analytics til at se, hvilke spørgsmål der stadig udløser flere kald.

## Kendt risiko: store svar

`search_courses` kan nu returnere op til 100 kurser pr. side, og `include=["content"]` gør hvert kursus større. Test det største tilfælde i Copilot Studio (fx spørgsmål 12 med `content`) for at sikre, at svaret ikke bliver afkortet eller afvist. Sænk grænsen i `server.py`, hvis det sker.

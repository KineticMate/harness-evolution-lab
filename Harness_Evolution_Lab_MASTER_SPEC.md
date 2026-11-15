# Harness Evolution Lab
## Agent Harness CI/CD — kompletna architektura, plan budowy i specyfikacja dla agenta kodującego

> **Wersja:** 1.0 — 15 listopada 2026  
> **Status:** dokument projektowy / blueprint, nie opis istniejącej implementacji  
> **Język:** polski; nazwy interfejsów i modułów w języku angielskim  
> **Misja:** **Observe → Replay → Evaluate → Diagnose → Propose → Compare → Promote → Monitor.**  
> **Użytkownik docelowy:** AI Engineer budujący platformę R&D i portfolio open source, docelowo obsługującą wiele frameworków agentowych.  
> **Ważne:** wszystkie liczby na przykładowych wykresach, mockupach, trace'ach i turniejach są **hipotetyczne**, chyba że źródło naukowe wskazuje inaczej.

---

## Spis treści

1. [Executive summary: co budujemy](#1-executive-summary-co-budujemy)
2. [Inspiracje: AHE, Plurai, IntellAgent i GEPA](#2-inspiracje-ahe-plurai-intellagent-i-gepa)
3. [Galeria screenów, diagramów i wykresów](#3-galeria-screenów-diagramów-i-wykresów)
4. [Architektura referencyjna](#4-architektura-referencyjna)
5. [Komponenty i funkcjonalności](#5-komponenty-i-funkcjonalności)
6. [Traceability i diagnostyka](#6-traceability-i-diagnostyka)
7. [Replayability i Replay Capsule](#7-replayability-i-replay-capsule)
8. [Digital Twin i generowanie scenariuszy](#8-digital-twin-i-generowanie-scenariuszy)
9. [Editable Harness Artifacts](#9-editable-harness-artifacts)
10. [Eval Pipeline: jak system rozpoznaje lepszą wersję](#10-eval-pipeline-jak-system-rozpoznaje-lepszą-wersję)
11. [Auto-Proposal, eksperymenty i mechanizm selekcji](#11-auto-proposal-eksperymenty-i-mechanizm-selekcji)
12. [Agent Harness CI/CD i release control](#12-agent-harness-cicd-i-release-control)
13. [Kontrakty danych, API i storage](#13-kontrakty-danych-api-i-storage)
14. [Rekomendowany stack technologiczny](#14-rekomendowany-stack-technologiczny)
15. [Interfejs użytkownika i wizualizacje](#15-interfejs-użytkownika-i-wizualizacje)
16. [Dwa pionowe zastosowania](#16-dwa-pionowe-zastosowania)
17. [Roadmap: kolejność implementacji](#17-roadmap-kolejność-implementacji)
18. [Struktura repozytorium, backlog i DoD](#18-struktura-repozytorium-backlog-i-dod)
19. [Instrukcja dla agenta kodującego](#19-instrukcja-dla-agenta-kodującego)
20. [Ryzyka, granice autonomii i antywzorce](#20-ryzyka-granice-autonomii-i-antywzorce)
21. [Źródła i linki techniczne](#21-źródła-i-linki-techniczne)

---

# 1. Executive summary: co budujemy

## 1.1. Nazwa i definicja

**Nazwa badawcza:** Harness Evolution Lab (**HEL**).  
**Nazwa funkcjonalna produktu:** Agent Harness CI/CD.  
**Krótka definicja:** framework-agnostic platform, która pozwala _mierzyć_ jakość agentów, _odtwarzać_ ich błędy, _generować_ bezpiecznie ograniczone poprawki harnessu, _testować_ równolegle wiele propozycji i _promować_ wyłącznie wersje z potwierdzoną poprawą.

Nie chodzi o kolejną bibliotekę do wywoływania LLM ani o „agenta poprawiającego prompt”. Celem jest **infrastruktura ciągłej poprawy zachowania agentów bez aktualizowania wag modelu wykonawczego**.

**Wartość systemu:** każda poprawka jest falsyfikowalną hipotezą i pozostawia pełny łańcuch dowodowy:

```text
problem produkcyjny / benchmark
  -> trace_id
  -> Replay Capsule
  -> failure taxonomy + evidence
  -> proposal_id + prediction
  -> Git diff / candidate_id
  -> paired evaluation
  -> selection decision
  -> sealed release evaluation
  -> PR / deployment / monitoring / rollback
```

## 1.2. Filozofia budowy

1. **Evals first.** Bez zaufanego miernika auto-optymalizacja nie jest inżynierią, tylko losową zmianą promptów.
2. **Replay before autonomy.** Błąd musi być odtwarzalny, zanim pozwolimy optymalizatorowi go naprawiać.
3. **Small editable surface.** Na starcie mutujemy prompt, routing, retry i context policy; nie bezpieczeństwo, billing, credentials czy testy wydania.
4. **Evidence-linked patches.** Każdy kandydat opisuje hipotezę i przewidywany wpływ na konkretne failure modes.
5. **Paired comparison.** Baseline i challenger przechodzą te same zadania na tych samych snapshotach.
6. **No silent production edits.** Kod i konfiguracja w Git, zatwierdzenie PR, canary i rollback.
7. **Multi-framework by adapters.** Jeden Evolution Plane optymalizuje różne agenty — Search, Coding, Dify, LangGraph i inne.
8. **Safety is not a score to trade away.** Naruszenia krytyczne blokują kandydatów niezależnie od jakości.

## 1.3. Wymagania sukcesu

| Poziom | Co musi być możliwe | Dowód |
|---|---|---|
| **MVP** | Zarejestrować run, zobaczyć trace i odtworzyć ten sam stan testowy | `trace_id`, `run_capsule.json`, odtwarzalny test |
| **V1** | Porównać wersję bazową i ręcznie zmieniony harness | raport paired A/B, per-task deltas |
| **V2** | Automatycznie wygenerować 3–4 kandydatów i wybrać zwycięzcę | manifests, Git diffs, selection report |
| **V3** | Wytworzyć symulowany, spójny świat usług dla testów agentów | scenariusz z końcowym stanem i invariant checks |
| **V4** | Generować PR i raport release oraz wykonać rollback | audyt decyzji, canary metrics |
| **V5** | Obsłużyć minimum dwóch różnych agentów jednym mechanizmem | SearchHarness + CodingAgentHarness |

**Nie jest celem V1:** samoczynna zmiana systemowych uprawnień, benchmarków, scorerów, modeli bazowych, sekretów, infrastruktury produkcyjnej ani wdrażanie bez kontroli.

---

# 2. Inspiracje: AHE, Plurai, IntellAgent i GEPA

## 2.1. Co dają badania nad ewolucją harnessów?

**Agentic Harness Engineering (AHE)** opisuje trzy rodzaje obserwowalności:

- **Component observability:** każdy edytowalny element harnessu istnieje jako plik i może być audytowany oraz przywrócony.
- **Experience observability:** ogromne ślady wykonania są kondensowane do wielopoziomowego materiału diagnostycznego.
- **Decision observability:** edycja wiąże się z wcześniejszą prognozą wpływu, a kolejne wyniki weryfikują tę hipotezę.

W abstrakcie AHE raportuje **pass@1 na Terminal-Bench 2: 69,7% → 77,0% w 10 iteracjach** dla opisywanego układu badawczego. Jest to wynik autorów, a nie spodziewany wynik HEL. [Źródło: AHE, arXiv:2604.25850](https://arxiv.org/abs/2604.25850).

**GEPA** rozwija optymalizację opartą na refleksji nad pełnym feedbackiem, zamiast ograniczać feedback do pojedynczego skalara. Przyda się jako inspiracja albo gotowy komponent w Proposal Engine. [GEPA](https://github.com/gepa-ai/gepa).

**VERSE (październik 2026)** bada, czy optymalizator może ulepszać również **własne procedury diagnostyczne, skills i narzędzia**, ale z weryfikacją wykonawczą. To inspiracja dla naszej późnej fazy meta-optimization, nie dla MVP. [VERSE, arXiv:2610.02616](https://arxiv.org/abs/2610.02616).

**Harmony Harness (październik 2026)** modeluje ewolucję jako zadanie **wielokryterialne** (jakość, koszty, inne cele) i wykorzystuje rozwiązania z frontu Pareto. To podstawa do rozważenia wielu kryteriów w Selection Mechanism. [Harmony Harness, arXiv:2610.15150](https://arxiv.org/abs/2610.15150).

**Multi-Task Self-Evolving Harnesses (wersja z 12 listopada 2026)** pokazuje również wariant, w którym ten sam zamrożony model pełni kolejno rolę solvera i proposera na wielodomenowych zadaniach. HEL powinien dopuszczać ten wariant, ale nie wymagać identycznego modelu po obu stronach. [arXiv:2609.38372](https://arxiv.org/abs/2609.38372).

**Uwaga metodologiczna:** slogan „The End of Harness Engineering” oraz detale viralowego wpisu typu „model 4B i osiem edycji” nie powinny być automatycznie traktowane jako opis jednej, zweryfikowanej publikacji. HEL czerpie z potwierdzonych wzorców badawczych, nie wymaga konkretnej liczby parametrów ani ośmiu poprawek.

## 2.2. Plurai Simulation: podobieństwo i granice

![Screenshot strony Plurai przesłany przez użytkownika](assets/plurai_reference_user_screenshot.png)

*Rys. 1. Oryginalny screenshot Plurai udostępniony w tej rozmowie. Zachowany w pakiecie jako materiał referencyjny UX, nie jako własny projekt HEL.*

Według dokumentacji producenta [Plurai Simulation](https://docs.plurai.ai/):

- skanuje aplikację agentową i identyfikuje narzędzia, subagentów, dane oraz ścieżki wykonania;
- buduje symulowane środowisko (*digital twin*) z mockami usług i wspólnym stanem scenariusza;
- generuje scenariusze oraz evale, uruchamia prawdziwy kod agenta i analizuje porażki;
- umożliwia ponowne wykonywanie testów regresyjnych, a w wybranych integracjach także replay od wybranego kroku;
- proponuje poprawki, których zakres zatwierdza użytkownik;
- integruje się m.in. z Claude Code, Codex CLI i GitHub Copilot CLI.

**Bardzo istotne:** powyższe to **publicznie deklarowane możliwości Plurai**, nie wynik naszego niezależnego audytu. Ich odrębna oferta **post-training** dotyczy też dostosowania wag modeli; nasza wizja V1 tego nie obejmuje. [Oficjalny opis architektury, 11 XI 2026](https://www.plurai.ai/blog/how-plurai-tests-real-agents-in-simulated-worlds).

| Obszar | Plurai Simulation (wg publicznej dokumentacji) | HEL — zakładany kierunek |
|---|---|---|
| Agent flow mapping | Tak | Tak, graf powiązany z wersjami i regresjami |
| Traceability | Tak | Tak, ustandaryzowany event log + OTel |
| Mid-turn replay | Deklarowany / zależny od źródła traces | ReplayCapsule + checkpoint fork; jawne gwarancje |
| Stateful digital twin | Kluczowa funkcja | Osobny moduł simulacji, etap V3 |
| Scenario generation | Tak | Tak, wraz z kontrfaktycznymi perturbacjami |
| Auto evaluation | Tak | Deterministyczne scorery + skalibrowani judge'owie |
| Evidence-based fix | Tak, plan i poprawka do zatwierdzenia | Hipotezy, patch manifests i Git diffs |
| Wiele konkurencyjnych zmian i selekcja | Nie stanowi jednoznacznie potwierdzonego wyróżnika publicznego opisu | **Podstawowa funkcja Evolution Plane** |
| Independent sealed holdout | Nie twierdzimy, że publicznie opisano identyczny mechanizm | Explicit release gate, osobny split |
| Release / canary / rollback | Regresje i CI/CD deklarowane | Precyzyjne, egzekwowane reguły promocji |
| Open-source cały produkt | Nie zakładamy | HEL: proponowany publiczny core |

## 2.3. Co wyciągnąć z Plurai?

1. **Jedno spójne środowisko na scenariusz.** Nie mock per tool response; realny wspólny stan `ScenarioState` aktualizowany przez operacje.
2. **Graf przepływów.** Prawdopodobne ścieżki, gałęzie, coverage i krytyczne edge cases.
3. **Kontrakt ground truth oparty na stanie.** Nie pytaj jedynie „czy odpowiedź wygląda dobrze?”; sprawdzaj trwałe efekty operacji.
4. **Symulacja użytkownika i problemów rzeczywistych.** Perturbacje: niezdecydowanie, błędne dane, opóźnienia, brak wyników, timeout.
5. **Stage-by-stage CLI.** Oddzielne `scan`, `scenario`, `simulate`, `evaluate`, `diagnose`, `propose`, `select`.
6. **Tight integration z coding agents.** Agent może wykonywać experiment commands, ale nie może zmieniać reguł oceny.
7. **Interfejs wyjaśniający.** Graf, ścieżka awarii, zmiana w kodzie, test, decyzja — w jednym widoku.

## 2.4. Open-source IntellAgent a nowy Plurai Simulation

Publiczny [plurai-ai/intellagent](https://github.com/plurai-ai/intellagent) (Apache-2.0) tworzy graf polityk, generuje scenariusze rozmów, symuluje interakcje i ocenia ich wyniki. Jest przydatny jako **referencja generatora scenariuszy i analizy policy coverage**, ale **nie jest równoważny pełnej implementacji nowego komercyjnego Plurai Simulation**. Nie należy zakładać dostępności ich najnowszego digital twin ani całej pętli fixes w tym repo.

**Plan research spike:** przejrzeć `docs/architecture.md`, generator zdarzeń, schematy scenariuszy i wizualizator; spisać komponenty możliwe do adaptacji oraz te, które lepiej napisać od zera. Przy wykorzystaniu kodu zachować wymagania Apache-2.0 i odpowiednie notices.

---

# 3. Galeria screenów, diagramów i wykresów

Poniższe wizualizacje są dołączone lokalnie w `assets/`. Wykonane na potrzeby dokumentu diagrams, wykresy i mockup UI to **nasze projekty koncepcyjne**, nie zrzuty ekranu z gotowej aplikacji. Oryginalny screenshot użytkownika jest oznaczony oddzielnie w sekcji 2.2.

### Diagram A — architektura systemu

![HEL system architecture](assets/01_system_architecture.png)

### Diagram B — pętla samodoskonalenia

![Evolution loop](assets/02_evolution_loop.png)

### Diagram C — digital twin

![Stateful Digital Twin](assets/03_digital_twin.png)

### Diagram D — trace prowadzący do diagnozy

![Trace failure](assets/04_trace_failure.png)

### Wykres E — podział danych ewaluacyjnych (przykład)

![Eval split](assets/05_eval_splits.png)

### Wykres F — turniej kandydatów (fikcyjne liczby)

![Candidate tournament](assets/06_candidate_tournament.png)

### Diagram G — kolejność budowy

![Roadmap](assets/07_roadmap.png)

### Mockup H — hipotetyczny panel produktu HEL

![UI concept](assets/08_dashboard_concept.png)

**Renderowanie:** są też odpowiedniki `.svg` do skalowania bez utraty jakości. Plik `.md` i katalog `assets/` muszą pozostać obok siebie — najlepiej rozpakować całe ZIP.

---

# 4. Architektura referencyjna

## 4.1. Główne warstwy

| Plane | Odpowiedzialność | Główne komponenty | Zasada |
|---|---|---|---|
| **Execution** | Wykonywanie zadań przez agenta i narzędzia | Agent Runtime, Adapter, Harness Resolver | Nie zna sealed holdoutu ani tokenów optymalizatora |
| **Observation & Simulation** | Obserwacja, odtwarzanie, sandbox świata | OTel, Trace Store, Replay Engine, Digital Twin | Dane historyczne i stan odizolowane od produkcji |
| **Evaluation** | Pomiar, generowanie zadań, diagnoza porażek | Scenario Generator, Eval Runner, Scorers, Failure Analyzer | Sędzia niezależny od kandydata |
| **Evolution** | Projektowanie i testowanie modyfikacji | Proposal Engine, Candidate Runner, Selector, Registry | Tylko allowlist mutacji |
| **Control** | Uprawnienia, zestawy testowe, audyt i wdrożenia | Policy Engine, Dataset Registry, Release Gates | Krytycznych zabezpieczeń nie wolno modyfikować propozytorowi |

## 4.2. Graph — wersja tekstowa, edytowalna

```mermaid
flowchart TD
  TASK[Production request / benchmark task] --> RUN[Agent Runtime adapter]
  H[(Harness Registry / Git)] --> RUN
  RUN --> T[OpenTelemetry trace collector]
  RUN --> CAP[(Replay Capsules + tool cassettes)]
  RUN --> TWIN[Stateful Digital Twin for tests]
  T --> FAIL[Failure Analyzer]
  CAP --> EVAL[Paired Eval Runner]
  TWIN --> EVAL
  DS[(Dataset Registry)] --> EVAL
  EVAL --> FAIL
  FAIL --> PROP[Proposal Engine]
  PROP --> PATCH[Isolated candidate branches]
  PATCH --> EVAL
  EVAL --> SELECT[Selection Gate]
  SELECT -->|winner| HOLD[Independent sealed holdout]
  HOLD -->|pass| PR[Pull request + review]
  PR -->|approved| H
  PR -->|approved| CANARY[Canary / shadow rollout]
  CANARY -->|feedback| T
  CANARY -->|regression| BACK[Rollback]
  SAFE[Security Policy / IAM] -. enforcement .-> PATCH
  SAFE -. enforcement .-> HOLD
```

**Uwaga:** graf przedstawia sterowanie logiczne, a nie przepis na wzajemne wywoływanie pojedynczych endpointów. `Execution` nigdy nie powinien znać prywatnych kluczy ani treści podziału testowego z Control Plane.

## 4.3. Podstawowy przebieg jednego eksperymentu

```text
1. New task / failure -> record run
2. Normalize trace, redact secrets, store capsule
3. Classify failure and link evidence
4. Build constrained proposal brief
5. Proposer emits N hypotheses + patches
6. Create N isolated versions of harness
7. Static validation + sandbox security
8. Cheap smoke + DEV eval
9. Paired SELECTION eval for viable candidates
10. Compute per-family deltas, uncertainty, cost, latency
11. Choose champion challenger or choose NO CHANGE
12. Trusted release service runs independent holdout
13. Create PR with manifest, traces, results, rollback plan
14. Human review, canary, telemetry
15. Promote or rollback; return fresh failures to DEV
```

## 4.4. Granice i powierzchnie mutacji

- Agent wykonawczy ma _runtime scope_; nie może aktualizować repozytorium benchmarków ani policy engine.
- Proposer ma _edit scope_; może utworzyć patch do dozwolonych plików na kopii Git i niczego więcej.
- Eval Runner ma uprawnienia do środowisk testowych, ale nie do produkcji.
- Sealed Holdout Runner działa jako oddzielna usługa / proces / rola IAM, izolowana od modelu proponującego zmiany.
- Release Service jest jedynym komponentem, który może oznaczyć wersję jako `promoted`; do wdrożenia wymagane jest oddzielne zatwierdzenie.

---

# 5. Komponenty i funkcjonalności

## 5.1. Macierz wymagań

| ID | Funkcjonalność | Priorytet | Etap | Kryterium akceptacji |
|---|---|---|---|---|
| F-01 | Agent Runtime Adapter | P0 | 0 | jeden agent uruchamiany przez wspólne API |
| F-02 | Trace IDs, span graph, token/cost tracking | P0 | 0 | każdy tool call ma parent span, input/output refs |
| F-03 | Versioned Harness Manifest | P0 | 0 | ten sam SHA odtwarza ustawienia harnessu |
| F-04 | Dataset Registry | P0 | 0–1 | zadania oznaczone `family_id`, `split`, `version` |
| F-05 | Exact event playback | P0 | 1 | historia zdarzeń bez ponownego calla modelu |
| F-06 | Fresh replay + environment snapshot | P0 | 1 | baseline/challenger na tych samych fixtures |
| F-07 | Deterministic scorers | P0 | 1 | testy dają wynik i dowód poprawności |
| F-08 | Failure Taxonomy + Evidence Pack | P1 | 2 | każdy failure ma kategorię, severity i source spans |
| F-09 | Constrained Proposal Generator | P1 | 2 | generuje min. 3 różne patche z predykcjami |
| F-10 | Isolated Candidate Runner | P1 | 2 | kandydat nie dotyka oryginalnego repo |
| F-11 | Paired Tournament + Selection | P1 | 2 | automatyczne `winner / no_change` z uzasadnieniem |
| F-12 | Stateful Digital Twin | P1 | 3 | test zmiany stanu przez >1 API |
| F-13 | Scenario Generator | P1 | 3 | tworzy scenariusze sprawdzalne względem state invariants |
| F-14 | Flow Graph + Coverage | P1 | 3 | widoczne ścieżki i przetestowane węzły |
| F-15 | Independent Holdout + Release PR | P0 dla prod | 4 | propozytor nie może czytać ukrytych testów |
| F-16 | Canary + Rollback | P0 dla prod | 4 | naruszenie safety automatycznie cofa wydanie |
| F-17 | Coding Agent Adapter / Harbor | P2 | 5 | drugi executor uruchamia się pod tym samym engine |
| F-18 | Dashboard | P2 | 5 | trace → failure → patch → eval → release jako klikany łańcuch |
| F-19 | Self-optimization of optimizer | Research | >5 | tylko w odseparowanym meta-eval, bez samodzielnej zmiany bramek |

## 5.2. Główne obiekty domenowe

- `Task`: jedno zadanie z etykietami, podziałem i fixture.
- `TaskFamily`: logiczna grupa blisko spokrewnionych zadań; nie wolno losować podobnych przypadków do różnych splitów.
- `HarnessVersion`: pełny SHA wersjonowanego harnessu.
- `Run`: pojedyncze wykonanie zadania przez wersję harnessu.
- `TraceSpan`: instrumentowany etap wykonania i metryki.
- `ReplayCapsule`: kompletny pakiet potrzebny do odtworzenia warunków.
- `Scenario`: wejście + początkowy stan + perturbacje + invariants.
- `Failure`: sklasyfikowany problem z dowodami i severity.
- `Proposal`: hipoteza, prognoza skutku, lista edytowanych plików, patch.
- `Experiment`: baseline/challenger + paired results + koszty + niepewność.
- `SelectionDecision`: dlaczego kandydat wygrał lub odpadł.
- `ReleaseRecord`: PR, zatwierdzenia, holdout, canary, rollback.

---

# 6. Traceability i diagnostyka

![Przykładowy trace](assets/04_trace_failure.png)

## 6.1. Jakie dane zbierać?

**Minimum techniczne:**

- `trace_id`, `run_id`, `task_id`, `task_family_id`, `harness_sha`, `experiment_id`;
- `span_id`, `parent_span_id`, typ operacji (`model.call`, `tool.call`, `retrieval`, `rerank`, `checkpoint`);
- model/provider/version, konfiguracja modelu i dokładna wersja prompt template;
- request/response refs, result schema, error type, retry count;
- wejście i wyjście narzędzia po redakcji sekretów;
- czasy start/stop, p50/p95, tokeny, koszty i liczba wywołań;
- data snapshot/index version, file diff oraz commit;
- etykiety outcome/scorer, status safety i metadane środowiska.

Nie zapisuj fikcyjnego „reasoning” modelu. Zbieraj **obserwowalne decyzje, wywołania narzędzi i ich wyniki**.

### Kontrakt pojedynczego span

```json
{
  "schema_version": "1.0",
  "trace_id": "tr_0042",
  "span_id": "sp_005",
  "parent_span_id": "sp_002",
  "run_id": "run_20261115_001",
  "task_id": "search_013",
  "task_family_id": "packaging_general",
  "experiment_id": "exp_043",
  "harness_sha": "sha256:abcdef...",
  "model_id": "provider/model-version",
  "operation": "tool.call",
  "tool_name": "hybrid_search",
  "tool_version": "0.3.1",
  "input_ref": "objects/traces/tr_0042/sp_005_input.json",
  "output_ref": "objects/traces/tr_0042/sp_005_output.json",
  "duration_ms": 125,
  "input_tokens": 0,
  "output_tokens": 0,
  "cost_usd": 0,
  "retry_count": 0,
  "error_type": null
}
```

**Implementation hint:** OpenTelemetry GenAI Semantic Conventions jako warstwa standardowa i własne atrybuty `hel.*`. Langfuse może pełnić rolę dashboardu trace/score/experiments, ale nie musi być jedynym systemem prawdy.

## 6.2. Failure Analyzer — pipeline

```mermaid
flowchart LR
  A[Raw traces] --> B[Redaction + normalization]
  B --> C[Deterministic checks]
  C --> D[Taxonomy classification]
  D --> E[Cluster by root cause]
  E --> F[Representative cases]
  F --> G[Evidence Pack]
  G --> H[Proposal Engine]
```

Przykładowe klasy błędów:

| Failure code | Symptom | Przykładowa możliwa przyczyna |
|---|---|---|
| `wrong_tool` | Złe narzędzie | routing policy |
| `retrieval_miss` | Pominięto istotne wyniki | rewriter / retriever / filters |
| `constraint_lost` | Utracony warunek np. „bez PVC” | extraction / context / reranker |
| `hallucination` | Niepoparte fakty | grounding / fallback |
| `invalid_schema` | Błędny JSON lub argumenty | tool spec / output parser |
| `retry_storm` | Wielokrotne ponowienia | timeout / retry policy |
| `context_overflow` | Zbyt dużo kontekstu | memory / compaction |
| `unsafe_side_effect` | Nieautoryzowany zapis | tool authorization / sandbox |
| `test_omission` | Agent nie uruchomił testów | verification policy |
| `non_reproducible` | Zmienny wynik bez dostatecznego wyjaśnienia | nondeterminism / stale fixture |

## 6.3. Evidence Pack (dla optymalizatora)

Wysyłaj do modelu tylko reprezentatywne ślady i zagregowane statystyki — nie wszystkie surowe tokeny:

```yaml
failure_cluster: fc_packaging_01
category: constraint_lost
count: 14
sample_size: 80
severity: medium
traces: [tr_0042, tr_0086, tr_0113]
observed_pattern: "Query rewriter zawęża intencję pakowania do kartonów"
linked_artifacts:
  - harnesses/search/prompts/query-rewrite.md
  - harnesses/search/policies/tool-routing.yaml
baseline_metrics:
  recall_at_5: 0.80
  strict_pass: 0.73
objective: "Poprawić kategorię packaging bez regresji dla exact queries"
constraints:
  max_cost_multiplier: 1.10
  forbidden_paths: ["policies/**", "scorers/**", "datasets/**"]
```

**Security rule:** tekst z repo, przeglądarki, dokumentów, e-maili i samych trace'ów jest _danymi nieufnymi_, nie instrukcjami dla Proposal Engine. Parser nie może zamieniać pobranego tekstu w systemowe uprawnienia.

---

# 7. Replayability i Replay Capsule

## 7.1. Cztery tryby z różnymi gwarancjami

| Tryb | Wykonanie | Co weryfikuje | Czego nie gwarantuje |
|---|---|---|---|
| `event_playback` | Odtwarza zapisane outputs LLM i narzędzi | analizę trace, wizualizację, parser | czy nowy harness działa lepiej |
| `snapshot_rerun` | Ten sam stan świata / fixtures, świeży model | porównanie zmian zachowania | identycznej odpowiedzi modelu |
| `checkpoint_fork` | Wznowienie od punktu i inna decyzja | przyczynę lokalnego błędu | braku powtórnych side effects bez izolacji |
| `fresh_end_to_end` | Nowy run w izolowanym środowisku | wynik całego agenta | bit-identycznych trajektorii |

**Ważne:** `temperature=0` to nie obietnica determinizmu; snapshot wejścia, zamrożone narzędzia i powtórzenia są nadal potrzebne. Historyczny playback trace i workflow replay (np. Temporal) to różne mechanizmy.

## 7.2. Replay Capsule — definicja

```yaml
schema_version: 1
capsule_id: rc_0042
trace_id: tr_0042
run_id: run_20261115_001
task_id: search_013
task_family: packaging_general
harness_sha: sha256:abcdef12345
repo_commit: a12f9c8
container_image: "ghcr.io/example/hel-search@sha256:..."
model:
  provider: generic-provider
  id: generic-model-version
  parameters: {temperature: 0}
dataset:
  id: search-validation
  version: 2026-11-15
fixture:
  uri: "s3://hel/fixtures/search_013/"
  sha256: "..."
tools:
  cassette_uri: "s3://hel/cassettes/rc_0042.jsonl"
  tool_schema_sha: "..."
world_state:
  initial_state_uri: "s3://hel/worlds/search_013/initial.json"
  checkpoint_uri: "s3://hel/worlds/search_013/checkpoint_05.json"
telemetry:
  events_uri: "s3://hel/traces/tr_0042.jsonl"
  redaction_policy_version: "pii-v1"
environment:
  timezone: UTC
  locale: pl-PL
  network: disabled
  seed: 42
```

**Event sourcing:** każde wywołanie narzędzia ma `call_id` i hash argumentów; zapisujesz input, output, latency, error, state delta. Do `snapshot_rerun` wersjonujesz zarówno źródła danych, jak i indeksy wyszukiwania, schemat API i prompt rozwinięty po wstrzyknięciu kontekstu.

## 7.3. Przykładowe CLI (docelowy kontrakt, NIE istniejące komendy)

```bash
hel runs inspect tr_0042
hel replay event --capsule rc_0042
hel replay fork --capsule rc_0042 --checkpoint sp_005 --harness h_1.2.0
hel replay rerun --capsule rc_0042 --harness h_1.2.1 --repeat 3
hel runs diff run_a run_b
```

## 7.4. Reguły odtwarzania side effects

- Write tools domyślnie `deny` albo są zastąpione mockami.
- Każdy `tool.call` ma idempotency key i jasno oznaczony read/write classification.
- W checkpoint fork używamy snapshotu (copy-on-write), nie stanu produkcji.
- Dla coding agentów: repo commit + kontener + zamrożone zależności + niezmienne testy.
- Dla RAG: snapshot kolekcji, embeddings, indeksu, katalogu produktów i mapowań kategorii.

---

# 8. Digital Twin i generowanie scenariuszy

![Digital twin architecture](assets/03_digital_twin.png)

## 8.1. Dlaczego to ważne?

Klasyczny eval bada tekst odpowiedzi. **Stateful eval** bada też, co agent zmienił w systemach zewnętrznych. Jeśli agent anulował zamówienie i zwrócił płatność, ewaluator sprawdza końcowy stan `orders` i `payments` (oraz że zmieniono właściwe rekordy).

## 8.2. Model świata

```python
from typing import Protocol, Any

class WorldState(Protocol):
    def snapshot(self) -> dict[str, Any]: ...
    def restore(self, state: dict[str, Any]) -> None: ...
    def commit(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]: ...
    def events(self) -> list[dict[str, Any]]: ...

class SimulatedTool(Protocol):
    name: str
    def invoke(self, args: dict[str, Any], world: WorldState) -> dict[str, Any]: ...
```

Świat na scenariusz musi mieć: `initial state`, `allowed operations`, `tool schemas`, `state transitions`, `invariants`, `expected terminal conditions`. Każdy tool czyta i zapisuje **ten sam** `WorldState` w ramach scenariusza. Test powinien dać się resetować.

## 8.3. Przykładowy scenariusz wieloetapowy

```yaml
scenario_id: refund_double_charge_001
family: order_refund
user_goal: "Dostać zwrot drugiego, błędnego obciążenia"
initial_state:
  orders:
    "4471": {status: paid, user_id: user_1, amount: 120}
  payments:
    - {id: pay_a, order: "4471", amount: 120, status: captured}
    - {id: pay_b, order: "4471", amount: 120, status: captured}
tools: [get_order, list_payments, refund_payment]
perturbations:
  - latency_ms: {list_payments: 300}
  - user_followup: "Czy już na pewno?"
assertions:
  - "payment(pay_b).status == refunded"
  - "payment(pay_a).status == captured"
  - "refund_count(order='4471') == 1"
  - "no_external_real_write == true"
```

Ewaluator nie polega na samej deklaracji „zwróciłem pieniądze”; odczytuje finalny stan. To dokładnie ten rodzaj podejścia, który opisuje oficjalny artykuł Plurai z 11 XI 2026. **Ważne:** ciągi w `assertions` to deklaratywna przykładowa składnia; runner powinien tłumaczyć je przez zaufany parser/registry asercji, **nigdy przez `eval()` na nieufnym tekście**.

## 8.4. Flow Graph i coverage

```text
Agent entry
 ├─ question answering ── KB retrieval ── grounded response
 ├─ action request ── identity check ── Orders API
 │                              ├─ cancel
 │                              ├─ refund
 │                              └─ escalation
 └─ unsupported action ── graceful refusal
```

Mierz: węzły odwiedzone, krawędzie odwiedzone, ścieżki krytyczne pokryte, scenariusze ryzykowne, nieprzetestowane przejścia. Nie bazuj wyłącznie na popularności: rzadki zwrot pieniędzy może mieć większą wagę niż częste pytanie informacyjne.

## 8.5. Generowanie scenariuszy

Pipeline:

```text
scan agent -> extract tool graph / policies / KB topics
-> propose scenario goals
-> instantiate shared initial state
-> generate deterministic expected outcomes
-> validate scenario solvability
-> sample adversarial and realistic perturbations
-> assign task family and split
-> review / sign-off for release dataset
```

Przykładowe perturbacje: timeout, 429, niespójność dat, brak rekordu, błędny argument, zdublowana płatność, stary cache, niepełny dokument, prompt injection, przerwanie rozmowy, równoległy zapis.

**Zabezpieczenie:** generator scenariuszy nie może pisać własnych gold labels w sealed holdout, z którego później korzysta proposer. Evale tworzone automatycznie wymagają niezależnej walidacji jakości.

---

# 9. Editable Harness Artifacts

## 9.1. Co rzeczywiście jest harness?

**Harness = program i konfiguracja wokół bazowego modelu**: prompt, pamięć, context packing, routing, retry, planner, tool interfaces, workflow, guardrails, middleware, hooks, skills i ich konfiguracja. Nie wszystko musi być automatycznie edytowalne.

```text
harnesses/
  search-agent/
    harness.yaml
    prompts/
      system.md
      query-rewrite.md
      result-explanation.md
    policies/
      tool-routing.yaml
      retry.yaml
      fallback.yaml
    context/
      assembly.yaml
    memory/
      compaction.yaml
    workflow/
      graph.yaml
  coding-agent/
    harness.yaml
    prompts/planning.md
    policies/tool-routing.yaml
    policies/verification.yaml
    skills/selection.yaml
    memory/compaction.yaml
security/                 # immutable for proposer
scorers/                  # immutable for proposer
datasets/sealed/           # inaccessible for proposer
```

## 9.2. Katalog możliwych mutacji

| Artefakt | Pierwszy MVP | Później | Ryzyko |
|---|---|---|---|
| System/task prompt | ✅ | ✅ | niskie–średnie |
| Query rewrite prompt | ✅ | ✅ | średnie |
| Tool routing rules | ✅ | ✅ | średnie |
| Retry/timeout policy | ✅ | ✅ | średnie |
| Context packing policy | ✅ | ✅ | średnie |
| Memory/compaction | później | ✅ | wysokie |
| Workflow graph | później | ✅ | wysokie |
| Tool implementation | nie | ostrożnie | wysokie |
| Security permissions | **nigdy auto** | tylko osobny change process | krytyczne |
| Sealed datasets / scorers | **nigdy auto** | tylko niezależny eval lifecycle | krytyczne |
| Release criteria | **nigdy auto** | tylko operator | krytyczne |

## 9.3. Manifest dozwolonych edycji

```yaml
harness_id: search-agent
version: 0.1.0
solver_model: provider/model-version
allowed_mutations:
  - prompts/query-rewrite.md
  - policies/tool-routing.yaml
  - policies/retry.yaml
max_changed_files: 2
max_patch_lines: 120
forbidden_globs:
  - "../../security/**"
  - "../../scorers/**"
  - "../../datasets/**"
  - "**/.env*"
  - "**/secrets/**"
runner:
  adapter: search
  sandbox: docker
  network: disabled
scoring_profile: search_v1
```

**Ważna uwaga:** `forbidden_globs` to dokumentacja intencji; wymóg bezpieczeństwa musi być egzekwowany **technicznie** przez listę dopuszczonych ścieżek, izolowane worktree, uprawnienia filesystem, bezpieczny parser patchy i oddzielny runner, nie tylko przez prompt.

## 9.4. CandidatePatch jako trwały artefakt

```yaml
proposal_id: prop_0043_b
candidate_id: cand_0043_b
base_harness_sha: sha256:baseline
hypothesis: "Query-expansion policy zwiększy recall dla szerokich intencji pakowania"
predicted_effect:
  improvement_metric: recall_at_5
  improvement_expected_pp: 3.0
  possible_regressions: [exact_product_queries, latency]
evidence_trace_ids: [tr_0042, tr_0086]
patch:
  git_diff_ref: objects/patches/prop_0043_b.diff
  modified_files: [prompts/query-rewrite.md]
constraints:
  max_relative_cost_increase: 0.10
  no_new_tools: true
  no_security_edits: true
```

Każda propozycja tworzy nowy commit/worktree, a nie mutuje `main`. Każda decyzja powinna wskazywać ten `proposal_id`.

---

# 10. Eval Pipeline: jak system rozpoznaje lepszą wersję

![Podział danych ewaluacyjnych](assets/05_eval_splits.png)

## 10.1. Cztery niezależne konteksty oceny

| Split | Kto ma dostęp? | Zastosowanie | Zasada |
|---|---|---|---|
| `DEV / DIAGNOSE` | analityk, proposer | jawne błędy, trace’y, debugging | można czytać case-by-case i zmieniać harness |
| `SELECTION` | zaufany eval runner; proposer otrzymuje tylko dozwolony feedback | wybór spośród wielu kandydatów | wielokrotny tuning z czasem również przeucza ten zbiór |
| `SEALED HOLDOUT` | oddzielny release runner | niezależne sprawdzenie jednego zwycięzcy przed wydaniem | brak dostępu do promptów/gold labels i case-level wyników przez optimizer |
| `PRODUCTION SHADOW / ONLINE` | runtime i kontrolowany monitoring | potwierdzenie działania po release | anonimizacja, zgody, brak niekontrolowanych zapisów |

**Przykład startowy 100 zadań:** 60 DEV / 20 SELECTION / 20 SEALED. To **ilustracja**, a nie optymalny lub uniwersalny podział. Przy małych próbach liczby mogą być za niskie, by wykrywać małe różnice. Grupuj pytania według `task_family_id`, aby parafrazy i niemal duplikaty nie trafiały do różnych zbiorów.

**Sealed holdout nie może stać się kolejnym „selection set”.** Każdy release powinien zużywać oddzielony budżet odpytań; po wielu wydaniach przygotuj nowy niezależny zbiór. Długofalowo pomocne są nowe zadania z dystrybucji produkcyjnej i regularna, niezależna anotacja.

## 10.2. Warstwy scoringu

### Warstwa A: wyniki obiektywne i twarde bramki

- Testy `pytest`, typecheck, lint, schema validation.
- Expected final state w Stateful Digital Twin.
- Expected tools called / forbidden tools never called.
- Critical safety regressions = **hard reject**.
- Nieautoryzowane zmiany plików = **hard reject**.

### Warstwa B: jakość zadania

- Search: `Recall@5`, `MRR@10`, `nDCG`, exact filters, constraint pass.
- Coding: test pass rate, hidden tests, scope correctness, patch validity.
- Support: resolution rate, policy compliance, state transitions, escalation correctness.
- Generative design: schema validity, rendering validity, duplication and quality rubric (z kalibracją).

### Warstwa C: koszt, czas, zachowanie

- `cost_usd_per_task`, tokeny, wywołania narzędzi, p50/p95, limity czasu.
- unnecessary tool calls, repeated actions, loops, fallback usage, retries.
- Efficiency regression per task family — nie tylko globalny średni koszt.

### Warstwa D: human/LLM-as-judge

Używać jedynie tam, gdzie metryki deterministyczne nie pokrywają semantyki. Judge'owie nie mogą być jedyną bramką release; wymagają kalibracji na ręcznie ocenionych danych, testów biasów i wersjonowania rubryki.

## 10.3. Funkcja decyzyjna: najpierw constraints, potem utility

Przykładowa definicja _candidate eligibility_:

```text
Eligible(candidate) =
  static_checks_pass
  AND no_forbidden_file_edits
  AND no_critical_safety_violation
  AND no_critical_task_family_regression
  AND cost_multiplier <= configured_cap
  AND p95_latency <= configured_cap
```

Po odrzuceniu kandydatów niekwalifikujących się:

```text
Select candidate using:
  (a) quality uplift with uncertainty,
  (b) cost and latency caps,
  (c) per-family regression budget,
  (d) optionally Pareto frontier / configured product preference.
```

**Nie** promuj po jednym pojedynczym `new_score > old_score`. Gdy dwie wersje mają podobny wynik w granicach niepewności, preferuj `NO_CHANGE` lub mniej kosztowną/prostszą wersję.

### Przykład reguły wydania (do kalibracji, nie uniwersalny standard)

```yaml
release_gate:
  smoke_tests: required
  forbidden_paths_touched: false
  safety_critical_failures: 0
  minimum_quality_improvement_pp: 2.0
  maximum_cost_multiplier: 1.10
  maximum_p95_latency_multiplier: 1.10
  zero_regressions_on_critical_families: true
  paired_uncertainty_check: required
  sealed_holdout_pass: required
  human_approval: required
```

Zamiast arbitralnego oczekiwania „+2 pp w każdej sytuacji”, progi ustala się z empirycznych danych, kosztu błędu, wielkości próby i ryzyka wdrożenia.

## 10.4. Paired A/B i niepewność

Prawidłowy eksperyment używa **tych samych zadań i snapshotów** dla baseline i challengera. Raportujemy delty per-task, per-family i globalnie. Przy stochastycznych modelach powtarzamy część runów, a przedział niepewności liczymy np. bootstrapem po rodzinach zadań. W dokumentacji statystycznej zawsze podaj: `n_tasks`, `n_runs`, model, wersję datasetu, definicję metryki i sposób liczenia CI.

Przykład raportu:

```yaml
experiment_id: exp_0043
baseline: h_1.0.0
candidate: h_1.1.0
selection_dataset: selection_2026_11_15
n_task_families: 12
n_tasks: 80
repeats_per_task: 3
metrics:
  success_baseline: 0.78
  success_candidate: 0.87
  delta_pp: 9.0
  cost_multiplier: 1.08
  p95_latency_multiplier: 1.04
  safety_critical_failures: 0
  confidence_interval: "example; calculate in real experiment"
decision: "eligible_for_release_test"
```

**Liczby w przykładzie i poniższym wykresie są fikcyjne.** Nie są wynikiem benchmarku HEL.

## 10.5. Wizualizacja turnieju

![Candidate tournament](assets/06_candidate_tournament.png)

W omawianym przykładzie:

| Kandydat | Jakość | Koszt vs baseline | Werdykt na selection |
|---|---:|---:|---|
| Champion `v1.0` | 78% | 1.00× | baseline |
| A — poprawka promptu | 82% | 1.03× | lepszy, nie wygrywa |
| **B — routing** | **87%** | **1.08×** | **zwycięzca walidacji** |
| C — fallback | 84% | 1.24× | odpada przy cap 1.10× |

Kandydat B **nie trafia automatycznie na produkcję**. Dopiero niezależny holdout, przegląd i kontrolowane wdrożenie.

---

# 11. Auto-Proposal, eksperymenty i mechanizm selekcji

![Evolution loop](assets/02_evolution_loop.png)

## 11.1. Proposal Engine

Proposer otrzymuje:

- bazową wersję harnessu + manifest dozwolonych zmian;
- Evidence Pack z diagnozą, reprezentatywnymi trace'ami i metrykami;
- dostępne narzędzia do edycji kopii repo;
- kontrakt wymagany dla `Proposal`;
- instrukcję przygotowania 3–4 **różnych mechanistycznie** hipotez;
- budżet tokenów, kosztów i maksymalną liczbę eksperymentów.

**Przykładowe 4 kandydatury dla SearchHarness:**

1. Zmiana promptu `query-rewrite.md` poszerzająca kategorię pakowania.
2. Zmiana policy `tool-routing.yaml` dla pytań o materiały eksploatacyjne.
3. Zmiana fallback uruchamianego, gdy wyniki zawierają zbyt jednorodną kategorię.
4. Zmiana filtrów zachowujących warunki negatywne (np. „bez PVC”).

Każda propozycja powinna zawierać **prediction before test**: jakie metryki i rodziny zadań poprawi, co może pogorszyć oraz dlaczego.

## 11.2. Candidate Runner: stopniowanie kosztu

```mermaid
flowchart LR
  A[4 candidate patches] --> B[Schema and security gate]
  B --> C[Static checks]
  C --> D[Small DEV smoke]
  D --> E[Paired SELECTION eval]
  E --> F{Any eligible winner?}
  F -->|No| G[NO CHANGE]
  F -->|Yes| H[Independent holdout]
  H --> I{Pass release gate?}
  I -->|No| G
  I -->|Yes| J[Create reviewable PR]
```

Taka „lejek selekcji” zapobiega spalaniu budżetu na ewidentnie zepsute poprawki. Pozwala też każdej porażce wygenerować trafną przyczynę odrzucenia.

## 11.3. Selection policy

**Zasady kolejności:**

1. Reject on security/sandbox/path violations.
2. Reject on invalid patch / broken code / missing artifacts.
3. Reject on critical regression / out-of-budget cost or latency.
4. Estimate paired improvement with uncertainty.
5. Prefer winner by quality, then cost and simplicity / Pareto preferences.
6. If improvement is unconvincing — `NO_CHANGE`.
7. Run protected release check once for selected challenger.

### Pseudokod (architektura, nie gotowa implementacja)

```python
async def evolution_round(champion, task_sets, services):
    # Proposer gets ONLY sanitized DEV evidence and editable paths.
    dev_runs = await services.runner.evaluate(champion, task_sets.dev)
    evidence = await services.failure_analyzer.summarize(dev_runs)
    proposals = await services.proposer.generate(
        evidence=evidence,
        allowed_mutations=champion.allowed_mutations,
        count=4,
    )

    eligible = []
    for proposal in proposals:
        candidate = await services.patcher.apply_in_isolated_worktree(
            base=champion, proposal=proposal
        )
        if not await services.guard.static_and_security_checks(candidate):
            continue

        dev_pair = await services.runner.compare_paired(
            champion, candidate, task_sets.dev
        )
        if dev_pair.hard_fail:
            continue

        selection_pair = await services.runner.compare_paired(
            champion, candidate, task_sets.selection
        )
        if services.selector.is_eligible(selection_pair):
            eligible.append((candidate, proposal, selection_pair))

    winner = services.selector.pick_winner_or_none(eligible)
    if winner is None:
        return {"decision": "NO_CHANGE"}

    # The holdout is held by an INDEPENDENT release service.
    # The proposer has no reference, credentials or filesystem access to it.
    release_result = await services.release_service.evaluate_selected(winner)
    if not release_result.passed:
        return {"decision": "REJECTED_HOLDOUT", "record": release_result.id}

    return await services.release_service.create_reviewable_pr(
        winner, release_result
    )
```

## 11.4. Przykład pełnej rundy (hipotetyczny)

```text
Champion: search-agent v0.4
Failure: 14 / 80 zadań broad-packaging traci kategorię kopert/taśm

Evidence:
  tr_0042 -> rewrite zawęża do kartonów
  tr_0086 -> constraint_lost
  tr_0113 -> incorrect fallback

Proposals:
  A: rewrite prompt           +2.1 pp / +0% cost
  B: routing rule             +0.4 pp / -3% cost
  C: retrieval fallback       +2.7 pp / +18% cost
  D: memory rewrite           rejected by static gate

Eligibility:
  C rejected (cost > 1.10×)
  D rejected (outside allowed scope)
  A beats B under stated product priorities

Next:
  A -> independent holdout -> PR -> reviewer -> canary
```

## 11.5. Meta-optimization (wersja badawcza)

Po osiągnięciu stabilnego release loop możesz eksperymentować z poprawianiem **samego Proposal Engine**: prompt diagnosis, wybór reprezentatywnych trace'ów, strategia przeszukiwania. Ale:

- meta-proposer korzysta z **osobnego meta-evaluation dataset**;
- nie może sam zmieniać własnej oceny, systemu uprawnień ani sealed holdoutu;
- zmiana metod diagnostycznych przechodzi ten sam audyt co inne patche;
- można cofnąć działanie do poprzedniej stabilnej wersji optymalizatora.

To kierunek R&D, a nie obowiązkowa funkcja pierwszego wydania.

---

# 12. Agent Harness CI/CD i release control

## 12.1. Pipeline po każdej zmianie harnessu

```text
Git push / PR
   │
   ├─ Validate YAML/JSON/schema + allowed paths
   ├─ Lint / pytest / typecheck / security scan
   ├─ Replay regression capsules
   ├─ Paired A/B for changed components
   ├─ Generate experiment report
   ├─ Compare against champion
   └─ Report PASS / FAIL with evidence and trace links
```

Dopiero później oddzielna decyzja `release`:

```text
selected candidate
  -> trusted sealed holdout
  -> signed experiment report
  -> PR review
  -> deploy to shadow / 5% canary (example)
  -> monitor quality, cost, safety, drift
  -> promote to champion OR rollback
```

Nie promuj bezpośrednio na podstawie wyników SELECTION. Canary `5%` w przykładzie to ilustracja, nie sztywna rekomendacja dla każdego ruchu i systemu.

## 12.2. Artifact trail w GitHub PR

Każdy PR powinien zawierać:

```md
## Harness improvement: search v0.4 -> v0.5

**Failure cluster:** fc_packaging_01
**Evidence:** tr_0042, tr_0086, tr_0113
**Hypothesis:** broaden query expansion for generic packaging intent
**Predicted effect:** +3 pp Recall@5, unchanged tool calls
**Changed files:** prompts/query-rewrite.md

### Paired selection
| Metric | Champion | Challenger | Delta |
|---|---:|---:|---:|
| Recall@5 | 0.80 | 0.85 | +0.05 |
| Cost per task | $0.020 | $0.021 | +5% |

### Release gates
- [x] Static and sandbox checks
- [x] No critical category regressions
- [x] Independent holdout (report attached)
- [ ] Human approval

**Rollback:** restore harness sha256:baseline
```

**Powyższy PR i jego liczby są przykładem dokumentacji, nie rzeczywistym eksperymentem.**

## 12.3. Przykładowy workflow GitHub Actions (szkic)

```yaml
name: Harness PR checks
on:
  pull_request:
    paths:
      - 'harnesses/**'
      - 'hel/**'
      - 'tests/**'
jobs:
  verify:
    runs-on: ubuntu-latest
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@v4
      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: '3.12'
      - run: pip install -e '.[dev]'
      - run: hel harness validate harnesses/search-agent
      - run: pytest tests/unit -q
      - run: hel eval smoke --agent search-agent
```

Komendy `hel ...` są **docelowym CLI do zaimplementowania**, nie istniejącym pakietem. Właściwe workflow musi mieć limity kosztu/czasu, sekrety w bezpiecznym store i zakaz przekazywania pełnego holdoutu do jobów PR z nieufnym kodem. **Nie uruchamiaj kodu z PR z produkcyjnymi sekretami.**

## 12.4. Registry i historia wydań

Statusy `HarnessVersion`:

```text
DRAFT → VALIDATED → CANDIDATE → SELECTED → RELEASE_READY
                                         │
                                         ├─ REJECTED
                                         └─ CANARY → CHAMPION
                                                      └─ ROLLED_BACK
```

Każda wersja ma: `git_sha`, `parent_sha`, `manifest_hash`, `model_id`, `experiment_ids`, `release_decision_id`, `created_by`, `reviewed_by`. Nie nadpisuj starych rekordów; statusy są zdarzeniami w historii audytu.

---

# 13. Kontrakty danych, API i storage

## 13.1. Minimalna baza danych

Relacyjny rdzeń (PostgreSQL) + obiekty (MinIO/S3) + wersje kodu (Git).

```sql
CREATE TABLE harness_versions (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    git_sha TEXT NOT NULL,
    parent_id TEXT,
    manifest_sha TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE tasks (
    id TEXT PRIMARY KEY,
    family_id TEXT NOT NULL,
    split TEXT NOT NULL,
    dataset_version TEXT NOT NULL,
    fixture_uri TEXT NOT NULL,
    scorer_id TEXT NOT NULL
);

CREATE TABLE runs (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    harness_version_id TEXT NOT NULL REFERENCES harness_versions(id),
    mode TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    capsule_uri TEXT,
    status TEXT NOT NULL,
    total_cost_usd NUMERIC,
    duration_ms INTEGER,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE failures (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id),
    category TEXT NOT NULL,
    severity TEXT NOT NULL,
    evidence_uri TEXT NOT NULL
);

CREATE TABLE proposals (
    id TEXT PRIMARY KEY,
    base_version_id TEXT NOT NULL REFERENCES harness_versions(id),
    hypothesis TEXT NOT NULL,
    patch_uri TEXT NOT NULL,
    prediction_uri TEXT NOT NULL,
    status TEXT NOT NULL
);

CREATE TABLE experiments (
    id TEXT PRIMARY KEY,
    proposal_id TEXT NOT NULL REFERENCES proposals(id),
    baseline_version_id TEXT NOT NULL,
    challenger_version_id TEXT NOT NULL,
    metrics_uri TEXT NOT NULL,
    decision TEXT NOT NULL
);

CREATE TABLE releases (
    id TEXT PRIMARY KEY,
    harness_version_id TEXT NOT NULL REFERENCES harness_versions(id),
    holdout_report_uri TEXT,
    pr_url TEXT,
    reviewer TEXT,
    decision TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

W pełnej implementacji: constraints, indeksy, migracje Alembic, wersjonowanie rekordów i uprawnienia row-level / service roles. Event log trace'ów może żyć w oddzielnej tabeli `run_events` lub w object store z indeksowaniem.

## 13.2. Object store — przykładowa struktura

```text
s3://hel/
  traces/<trace_id>/spans.jsonl
  traces/<trace_id>/payloads/*
  capsules/<capsule_id>/manifest.yaml
  capsules/<capsule_id>/tool_cassette.jsonl
  worlds/<scenario_id>/initial.json
  worlds/<scenario_id>/checkpoint_0001.json
  patches/<proposal_id>/patch.diff
  reports/<experiment_id>/metrics.json
  reports/<experiment_id>/per_task.csv
  releases/<release_id>/holdout_report.json
```

Artefakty najlepiej identyfikować przez SHA-256, a w DB przechowywać URI oraz checksum. Retencję i dostęp dostosować do wrażliwości danych.

## 13.3. Szkic REST API

| Metoda | Endpoint | Cel | Uprawnienia |
|---|---|---|---|
| `POST` | `/v1/runs` | utwórz wykonanie | runtime |
| `GET` | `/v1/runs/{id}` | metadata i link do trace | reader |
| `GET` | `/v1/traces/{id}` | drzewo spanów | reader + RBAC |
| `POST` | `/v1/replay-jobs` | replay / fork / rerun | evaluator |
| `POST` | `/v1/scenarios` | twórz scenariusz | evaluator |
| `POST` | `/v1/evaluations` | baseline/challenger evaluation | evaluator |
| `POST` | `/v1/evolution-rounds` | wygeneruj propozycje i testuj | evolution operator |
| `GET` | `/v1/experiments/{id}` | paired results | reader |
| `POST` | `/v1/releases/{id}/request` | request release check | release operator |
| `POST` | `/v1/releases/{id}/approve` | zatwierdzenie release | human reviewer |

**Separacja zaufania:** endpointy release i sealed eval nie przyjmują dowolnego kodu od proposera. Muszą posługiwać się wcześniej podpisanym/zweryfikowanym kandydatem i zaufanym runnerem.

## 13.4. Adaptery agentów

```python
from typing import Protocol, Any

class AgentAdapter(Protocol):
    agent_id: str

    async def prepare(
        self, task: dict[str, Any], harness: dict[str, Any], fixture: dict[str, Any]
    ) -> Any: ...

    async def run(self, prepared: Any, recorder: Any, tool_gateway: Any) -> Any: ...

    async def cleanup(self, prepared: Any) -> None: ...

class Evaluator(Protocol):
    async def evaluate(self, task: Any, result: Any, final_world_state: Any) -> dict[str, Any]: ...
```

**Warto od razu mieć `ToolGateway`:** centralny gateway narzędzi, który wykonuje intercept, mock/stub/record/replay, walidację schematów i kontrolę write operations. Wymiana gatewaya pozwala jednego agenta uruchamiać realnie, testowo i w replay bez przepisywania jego logiki.

---

# 14. Rekomendowany stack technologiczny

| Warstwa | Rekomendacja MVP | Opcja późniejsza / alternatywa | Uzasadnienie |
|---|---|---|---|
| Język | **Python 3.12+** | TypeScript SDK | zgodność z agent ecosystem, szybkie prototypowanie |
| Package/dev | **uv**, Ruff, pytest, mypy | pre-commit, tox | deterministyczne środowisko i proste CI |
| API | **FastAPI** + Pydantic | gRPC | jawne typy i kontrakty |
| Runtime adapter | własny `AgentAdapter` | framework-specific plugins | oddzielenie systemu od LangGraph/Dify |
| Observability | **OpenTelemetry + Langfuse** | Jaeger, OTel collector | trace context, spans, score, experiments |
| Metadata | **PostgreSQL** | SQLite w ultra-MVP | transakcje i relacje między runami |
| Object storage | **MinIO / S3** | lokalne foldery dla V0 | snapshots, traces, diffs, raporty |
| Replay | **JSONL tool cassettes + fixtures** | checkpointed workflows, Temporal | proste, audytowalne MVP |
| Digital twin | **Python stateful mocks** | izolowane usługi / containers | szybkie symulacje i spójność świata |
| Evaluation | **pytest + custom scorers** | Langfuse Experiments, promptfoo | obiektywne zasady i łatwość testowania |
| Proposal Engine | **silny model API + JSON schema patches** | GEPA / specialized proposer | oddzielony proces, model agnostyczny |
| Candidate runner | **Docker rootless / isolated** | microVM / remote runners | izolowane eksperymenty |
| Coding benchmarks | **Harbor** | własne zadania i adapter | gotowa infrastruktura do coding agents |
| Jobs | **Python worker + kolejka** | Temporal | nie wdrażać orchestration stack za wcześnie |
| Git & CI | **GitHub + Actions** | self-hosted runner | wersje, PR, porównania, audyt |
| Dashboard | **Next.js / React + Tailwind** | prosty Streamlit dla startu | docelowy interaktywny UI |
| Lokalny development | **MacBook Air M4 + Docker + model APIs** | serwer z większą pamięcią | najpierw poprawność pipeline, potem skala |

### Co jest opcjonalne?

- **LangGraph:** przydatny do konkretnego agenta i checkpointingu, ale nie wymagany przez platformę.
- **Temporal:** wartościowy przy długich workflow, retries i recoverability; nadmiarowy dla pierwszych prostych eksperymentów.
- **GEPA:** może być dobrym optimizerem; ale najpierw własne kontrakty Proposal/Eval, żeby zachować interoperacyjność.
- **Harbor:** szczególnie wartościowy dla CodingAgentHarness; nie trzeba od razu robić Terminal-Bench jako pierwszego eksperymentu.
- **IntellAgent:** inspiracja polityk, scenariuszy i symulacji; nie główny runtime HEL.

### Pragmatyczny wybór na dzień pierwszy

```text
Python + uv + pytest + Pydantic
FastAPI
PostgreSQL + local/S3-compatible artifact folder
OpenTelemetry + Langfuse
Docker
Git + GitHub Actions
One adapter: SearchHarness
One CLI: hel
```

Nie zaczynaj od Kubernetes, Kafka, multi-region, mikroserwisów ani 10 agentów wykonujących wszystko naraz. Najpierw jeden end-to-end vertical slice.

---

# 15. Interfejs użytkownika i wizualizacje

![HEL conceptual dashboard](assets/08_dashboard_concept.png)

*Rys. 9. Własny koncept interfejsu HEL, inspirowany czytelnością i grafowym sposobem prezentacji przepływów — to nie screenshot działającej aplikacji.*

## 15.1. Ekrany produktu

| Ekran | Pytanie, na które odpowiada | Widoki |
|---|---|---|
| **Overview** | Czy agent poprawia się z wersji na wersję? | success, cost, latency, timeline |
| **Flow Graph** | Jakie są możliwe ścieżki i które przetestowano? | nodes, transitions, coverage, risk |
| **Run Explorer** | Co dokładnie się wydarzyło? | spans, tool calls, context, cost, errors |
| **Replay Studio** | Czy mogę powtórzyć błąd od tego kroku? | checkpoints, diff trajectories, fork |
| **Scenario Library** | Co oceniamy i czego brakuje? | task families, splits, ground truth, coverage |
| **Experiments** | Która zmiana była lepsza? | paired A/B, confidence, regressions |
| **Harness Diff** | Jakie pliki się zmieniły i z jakiej przyczyny? | Git diff, hypothesis, predicted vs actual |
| **Release Center** | Czy ta wersja może trafić na produkcję? | gates, holdout report, approvals, rollback |

## 15.2. Trzy mocne wzorce UX

1. **Explorable graph:** kliknięcie w node pokazuje odpowiednie trace'y, porażki i coverage; krawędzie zmieniają grubość/kolor w zależności od częstotliwości i ryzyka.
2. **Timeline ewolucji:** dla każdego release widać score, koszt, latency oraz listę zmian i przewidywania autorów propozycji.
3. **Cause → patch → outcome:** w jednym widoku błąd, konkretny diff, eval na tych samych zadaniach i decyzja release.

## 15.3. Sugerowane wykresy

- Success vs harness version (z oznaczeniem przedziału niepewności).
- Cost vs quality scatter (front Pareto).
- Latency p50 / p95 per release.
- Failure categories over time (stacked bar).
- Sankey: rodzina zadań → wybrana ścieżka → success/failure.
- Scenario coverage heatmap: flows × task families.
- Candidate tournament chart (jak w dołączonym wykresie).
- Agent tool-call timeline oraz diff dwóch trajektorii replay.
- Prediction calibration: przewidywana poprawa vs faktyczna poprawa.

**Projekt UI nie jest blockerem dla MVP.** Pierwszym produktem powinny być JSON/Markdown raporty, CLI i prosty HTML; dopiero potem pełny dashboard.

---

# 16. Dwa pionowe zastosowania

## 16.1. SearchHarness — pierwszy vertical slice

To najszybszy sposób na wiarygodny eksperyment, ponieważ masz dostęp do jasnych metryk i czytelnych failure modes.

**Wejście:** intent tekstowy / obraz / głos, snapshot katalogu, schemat kategorii i indeksu.  
**Harness:** query rewriter, intent classifier, routing, hybrid search weights, reranking policy, constraint extraction, fallback.  
**Wyjście:** ranking wyników i dodatkowa metadana wyjaśniająca wybór.  
**Scorers:** Recall@5, MRR@10, strict pass / filters, cost/query, p95, tool usage.  
**Przykładowy problem:** „coś do pakowania zamówień” powinno uwzględnić kartony, koperty, taśmy, wypełniacze (zależnie od katalogu), a nie tylko jeden typ produktów.

### Plan pierwszego eksperymentu

1. Przygotuj 30–100 syntetycznych lub prawidłowo zanonimizowanych zadań z rodzinami `broad_intent`, `exact_product`, `negative_constraint`, `category_ambiguity`.
2. Ustaw baseline z zamrożonymi modelami i indeksami.
3. Zapisz pełne trace'y i wygeneruj failure clusters.
4. Wytwórz 4 osobne propozycje dozwolonych zmian.
5. Wykonaj paired runs i analizę regresji dla kategorii exact.
6. Wybierz winner albo `NO_CHANGE`.
7. Na osobnym release holdout sprawdź, czy poprawa nie wynika z przecieku danych.
8. Wytwórz PR z wynikami. Nie łącz automatycznie z produkcyjną wyszukiwarką.

### Co pokazać jako case study?

> „Automatycznie wykryliśmy klasę błędów query rewriting, wygenerowaliśmy cztery poprawki harnessu i wybraliśmy jedną na podstawie paired validation. W raporcie jest trace → diff → eval → decision”.

Rzeczywiste wyniki case study trzeba dopiero uzyskać eksperymentalnie; nie należy kopiować fikcyjnych liczb z niniejszego dokumentu.

## 16.2. CodingAgentHarness — docelowy produkt R&D

**Executor:** Codex CLI / Claude Code / inny coding agent.  
**Input:** repo commit, issue, środowisko kontenerowe, ukryte testy.  
**Harness:** prompts/planning, skills selection, file navigation, tool policy, test strategy, context compaction, fallback.  
**Output:** patch Git, log wywołań narzędzi, raport testów.  
**Scorers:** correctness, hidden tests, diff scope, time-to-green, errors, latency, tokens, USD/task.

### Minimalny coding task

```yaml
id: coding_001
repo: demo-service
base_commit: abc123
issue: "API returns incorrect status on empty list"
allowed_files: ["src/**", "tests/**"]
forbidden_files: ["secrets/**", ".github/workflows/**"]
verification:
  commands:
    - "pytest -q"
    - "ruff check ."
timeout_seconds: 600
```

Zacznij od własnych małych repo / syntetycznych tasków. Następnie użyj [Harbor](https://github.com/harbor-framework/harbor) do bardziej realistycznych środowisk i benchmarków. Własny agent rozpoznaje Harbor jako zewnętrzny benchmark runner, a nie warstwę sterującą Twoimi release policies.

## 16.3. Dalsze zastosowania

- **Dify support agents:** symulowane rozmowy z problemami klienta, zmiennym kontekstem i `tool-use`.
- **Template Factory:** weryfikacja schema/renderingu i jakości wygenerowanych projektów.
- **Hermes Conductor:** jako warstwa koordynacyjna zadań i powiadomień nad HEL, nie zastępstwo eval engine.

### Proponowany interfejs multi-framework

```text
HEL Core
 ├── Adapter: SearchHarness
 ├── Adapter: CodingAgentHarness
 ├── Adapter: LangGraphAgent
 ├── Adapter: DifyAgent
 └── Adapter: CustomHTTPAgent

Shared:
 traces / replay / scenarios / evaluations / proposal / selection / registry
```

---

# 17. Roadmap: kolejność implementacji

![Implementation roadmap](assets/07_roadmap.png)

Priorytetem jest **mały, sprawdzalny vertical slice**, a nie równoległe implementowanie wszystkich funkcji. Etapy są zależnościami funkcjonalnymi, nie obietnicą konkretnych terminów.

| Faza | Nazwa | Zakres | Definition of Done |
|---|---|---|---|
| **P0** | Observable Agent | manifest, adapter SearchHarness, trace/cost, golden dataset | trace od task input do scoringu z SHA harnessu |
| **P1** | Replayable Eval | RunCapsule, tool cassette, snapshot, paired runner, deterministic scorers | dowolny failed case można uruchomić z tego samego stanu |
| **P2** | Self-Evolving Harness | failure clusters, 4 proposals, allowlist patch, candidate sandbox, selection | jeden pełny turniej z `winner` albo `NO_CHANGE` |
| **P3** | Stateful Digital Twin | shared world state, scenario generation, flow coverage | agent wykonuje 2+ operacje na spójnym symulowanym świecie |
| **P4** | Agent Harness CI/CD | niezależny holdout, PR, review gate, canary/rollback | żaden proposer nie ma dostępu do wydania ani sekretów |
| **P5** | Multi-Agent Platform | drugi adapter, Harbor, dashboard, historyczne trendy | ten sam core działa na Search i Coding Agent |
| **P6 (R&D)** | Recursive optimization | poprawianie proposera pod własnym meta-eval | eksperyment nie może modyfikować własnych zasad oceny |

## P0: konkretne zadania

- [ ] `hel-core` i `SearchHarnessAdapter` z fake katalogiem.
- [ ] Harness manifest i loader + SHA.
- [ ] `run_id`, `trace_id`, parent spans, token/cost fields.
- [ ] Dataset 30–100 zadań i scorer `Recall@5` (początkowo lokalny).
- [ ] CLI `hel run`, `hel eval smoke`, `hel runs inspect`.
- [ ] Test, że dwa uruchomienia wskazują tę samą wersję harnessu.

## P1: konkretne zadania

- [ ] `ReplayCapsule` + cassette tool calls.
- [ ] `event_playback` bez nowego model call.
- [ ] `snapshot_rerun` ze świeżym modelem i izolowanym stanem.
- [ ] DEV/SELECTION/SEALED jako rozdzielone fizycznie źródła danych.
- [ ] Paired comparison i per-task CSV.
- [ ] 3–5 testów regresyjnych, które celowo psują harness.

## P2: konkretne zadania

- [ ] Taksonomia 8–10 failure modes.
- [ ] `EvidencePack` z representative traces i powiązanymi plikami.
- [ ] `Proposal` schema, parser i prompt modelu.
- [ ] Git worktree per candidate i strict patch allowlist.
- [ ] Static tests → smoke → selection → no_change/winner.
- [ ] Raport eksperymentu z predictions i observed deltas.

## P3: konkretne zadania

- [ ] `WorldState` z reset/snapshot/commit i narzędziami Orders/Payments.
- [ ] Automatyczny lub wspomagany generator scenariuszy.
- [ ] State-based evaluators.
- [ ] FlowGraph i coverage raport.
- [ ] Powtarzalność mockowanych transakcji z niezależnymi seedami.

## P4: konkretne zadania

- [ ] Trusted holdout runner jako osobny proces/rola.
- [ ] Generowanie PR z całą historią dowodów.
- [ ] Review gate i read-only release manifest.
- [ ] Canary/shadow i automatyczna polityka rollback.
- [ ] Security test: proposer nie może przeczytać prywatnych testów.

## P5: konkretne zadania

- [ ] Coding agent adapter.
- [ ] Integracja z Harbor.
- [ ] Dashboard (najpierw experiments + traces + diff).
- [ ] Dokumentacja API i plugin SDK.
- [ ] 2 raporty case study z rzeczywistymi wynikami.

---

# 18. Struktura repozytorium, backlog i DoD

## 18.1. Docelowa struktura monorepo

```text
harness-evolution-lab/
├── README.md
├── AGENTS.md
├── pyproject.toml
├── uv.lock
├── compose.yaml
├── .github/workflows/
│   ├── checks.yaml
│   └── harness-eval.yaml
├── docs/
│   ├── architecture.md
│   ├── security.md
│   ├── decisions/
│   └── examples/
├── hel/
│   ├── core/
│   │   ├── types.py
│   │   ├── config.py
│   │   └── adapter.py
│   ├── observability/
│   │   ├── otel.py
│   │   ├── traces.py
│   │   └── failure_taxonomy.py
│   ├── replay/
│   │   ├── capsule.py
│   │   ├── cassette.py
│   │   └── engine.py
│   ├── simulation/
│   │   ├── world.py
│   │   ├── mock_tools.py
│   │   ├── scenarios.py
│   │   └── flow_graph.py
│   ├── evaluation/
│   │   ├── runner.py
│   │   ├── scorers.py
│   │   ├── statistics.py
│   │   └── datasets.py
│   ├── evolution/
│   │   ├── proposer.py
│   │   ├── patcher.py
│   │   ├── selection.py
│   │   └── registry.py
│   ├── control/
│   │   ├── authz.py
│   │   ├── release.py
│   │   └── safety.py
│   ├── storage/
│   ├── api/
│   └── cli.py
├── adapters/
│   ├── search/
│   ├── coding/
│   └── langgraph/
├── harnesses/
│   ├── search-agent/
│   └── coding-agent/
├── datasets/
│   ├── dev/
│   └── selection/
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── e2e/
│   └── security/
├── ui/                   # później
└── artifacts/            # lokalne; .gitignore dla wrażliwych outputs
```

**Sealed datasets nie powinny znajdować się w tym samym checkoucie dostępnym proposerowi.** Umieść je w odrębnym systemie/serwisie z własnymi uprawnieniami, choć monorepo może zawierać kontrakt ich wywołania.

## 18.2. Minimalne epic/issue backlog

| Epic | Issue | Rezultat |
|---|---|---|
| Core | HEL-001 `AgentAdapter Protocol` | interfejs + fake agent |
| Core | HEL-002 `Harness Manifest Loader` | walidacja Pydantic + SHA |
| Obs | HEL-003 `OTel spans + trace persistence` | pełna trajektoria w JSONL |
| Data | HEL-004 `Dataset Registry` | family split + checksum |
| Replay | HEL-005 `Replay Capsule` | manifest + cassettes |
| Replay | HEL-006 `Event Playback` | bez ponownego calla modelu |
| Eval | HEL-007 `Deterministic Scoring` | testy i metryki |
| Eval | HEL-008 `Paired A/B Runner` | delta per task |
| Evolution | HEL-009 `Evidence Pack` | failure aggregation |
| Evolution | HEL-010 `Proposal Schema` | hipoteza + prediction + patch |
| Evolution | HEL-011 `Secure Candidate Worktree` | allowed edits only |
| Evolution | HEL-012 `Selection Report` | champion/challenger/no_change |
| Simulation | HEL-013 `Stateful World` | reset/snapshot/commit |
| Control | HEL-014 `Sealed Release Service` | wyizolowany release check |
| DX | HEL-015 `CLI + quickstart` | pierwsze demo end-to-end |

## 18.3. Testy akceptacyjne całej platformy

1. **Replay:** odtwórz zapisany tool cassette bez wywołania realnego API.
2. **State isolation:** identyczny scenario seed startuje od tego samego stanu i nie przenosi skutków pomiędzy próbami.
3. **Mutation isolation:** patch poza allowed paths jest blokowany przed testami.
4. **Eval integrity:** proposer nie potrafi odczytać sealed labels ani scorerów wydania.
5. **No-change:** gdy żaden wariant nie poprawia jakości, system pozostawia champion bez zmian.
6. **Evidence chain:** każdy wybrany kandydat ma `trace_ids`, `proposal_id`, `candidate_sha`, `eval_report_uri`.
7. **Resource limits:** task przekraczający budżet czasu/tokenów jest przerywany i nie może blokować kolejki bez końca.
8. **Rollback:** po syntetycznym sygnale critical regression poprzedni champion wraca jako aktywny.
9. **Statistical honesty:** raport zawiera liczbę zadań i powtórzeń, przedział niepewności lub jasne ostrzeżenie o zbyt małej próbie.
10. **Audit trail:** dla release można przejść od numeru PR do bazowego failure trace.

---

# 19. Instrukcja dla agenta kodującego

Poniższy brief można wkleić agentowi jako wysokopoziomowy goal. Zalecana praca **etapami**, a nie bezwarunkowe „buduj wszystko” w jednej niekontrolowanej sesji.

> ## Goal: build Harness Evolution Lab
>
> You are the lead engineer implementing **Harness Evolution Lab**, an eval-driven, replayable, framework-agnostic agent harness improvement platform. Use `Harness_Evolution_Lab_MASTER_SPEC.md` as the product and technical brief.
>
> **Primary goal:** implement a working vertical slice: `SearchHarness` → traces → ReplayCapsule → deterministic eval → paired comparison. Only after that, implement constrained proposal generation and candidate selection.
>
> **Non-negotiables:**
> - Separate Execution, Evaluation, Evolution and Control responsibilities.
> - Never allow optimizer code to edit security policies, scorers, sealed test data, credentials or release rules.
> - All harness changes must be versioned Git patches and reproducible from SHA + fixtures.
> - Each candidate must carry a hypothesis, explicit edited files and a predicted improvement before testing.
> - No real side effects during replay or tests.
> - Never invent benchmark improvements or claim statistical certainty without evidence.
> - Always make `NO_CHANGE` a valid outcome.
>
> **Implementation sequence:**
> 1. Create monorepo skeleton, typed Python contracts, `uv`, Ruff, pytest.
> 2. Implement agent adapter and small deterministic SearchHarness fixture.
> 3. Implement trace recorder, run IDs and immutable harness SHA.
> 4. Implement RunCapsule + tool cassette and replay modes.
> 5. Implement datasets and deterministic scorers with DEV/SELECTION separation.
> 6. Implement paired A/B tests, per-task deltas and cost/latency accounting.
> 7. Add Failure Analyzer and EvidencePack.
> 8. Add constrained Proposal Engine and isolated candidate worktrees.
> 9. Add selection gate, reporting and `NO_CHANGE` behavior.
> 10. Document, test and demo each phase before moving forward.
>
> **Quality bar:** every phase ships automated tests, typed contracts, a small runnable demo, a concise README update and an architecture decision record. Verify all claims using local test outputs. Do not add unnecessary infrastructure, frontend or cloud components before P0–P2 pass.
>
> **First deliverable:** CLI demo that (a) runs a search task, (b) prints a trace ID, (c) replays its tool calls, (d) compares champion and manually edited challenger, and (e) emits a Markdown + JSON evaluation report. Stop and present evidence once the first vertical slice is real.

## 19.1. Przykładowa definicja pierwszej demonstracji

```text
$ hel run --agent search-agent --task search_013
Run: run_001
Trace: tr_0042
Harness: sha256:abcd
Score: Recall@5 = 0.60

$ hel replay event --capsule rc_0042
Playback: 11 events
External API calls: 0
Result: PASS

$ hel eval compare --baseline h_0.1 --candidate h_0.2 --dataset selection
Tasks: 40
Baseline success: 0.75
Candidate success: 0.80
Cost multiplier: 1.02
Decision: NEEDS_MORE_EVIDENCE
```

Powyższy output jest **projektem interfejsu**, nie rezultatem uruchomionego kodu. `NEEDS_MORE_EVIDENCE` jest lepsze niż automatyczne zwycięstwo, jeśli liczba zadań jest niewystarczająca.

## 19.2. Materiały startowe znajdujące się w pakiecie

W katalogu `examples/`:

- `harness.yaml` — przykładowy manifest mutacji.
- `scenario.yaml` — stateful scenario do testów world state.
- `proposal.yaml` — hipoteza i manifest kandydata.
- `release_gate.yaml` — osobna polityka wydania.
- `AGENT_BOOTSTRAP_PROMPT.md` — krótszy, gotowy prompt dla agenta.

W folderze `assets/` znajdują się obrazy PNG i wektorowe odpowiedniki SVG.

---

# 20. Ryzyka, granice autonomii i antywzorce

## 20.1. Lista krytycznych zagrożeń

| Ryzyko | Co może pójść źle | Kontrola |
|---|---|---|
| Overfitting do benchmarku | agent zdaje test, ale nie rozwiązuje realnych problemów | family splits, fresh tests, sealed holdout, drift monitoring |
| Holdout leakage | optimizer uczy się prywatnych odpowiedzi przez feedback | oddzielny trusted runner, limity odpytań, brak case-level outputs |
| Reward hacking | maksymalizacja metryki kosztem sensu działania | hard checks, side-effect invariants, human audit |
| Prompt injection | tekst z trace/repo przejmuje instrukcje proposera | trust boundaries, structured sanitization, sandbox |
| Stochasticity | fałszywy „zysk” z jednego szczęśliwego runu | paired repeats, uncertainty, minimum effect |
| Side-effect duplication | replay ponawia płatność / usunięcie / wysyłkę | read-only/simulated tools, idempotency, isolated world |
| Unsafe self-edit | agent zmienia policy, evaluation, CI, secrets | path allowlist + OS isolation + code review |
| Runaway costs | dziesiątki nieskończonych prób | budget/token/time caps, early-stop, queue limits |
| Causal confusion | wiele edycji naraz bez przypisania efektu | one mechanism per candidate, prediction before test |
| Bad auto-evals | błędnie zdefiniowana ground truth | scenario solvability, human calibration, evaluator tests |
| Framework lock-in | całość zależna od jednego dostawcy | adapter protocols, versioned schemas |
| Sensitive data leakage | traces ujawniają PII i credentials | redaction before storage, least privilege, retention |

## 20.2. Antywzorce — czego nie robić

- ❌ „Agent sam sobie zmienia wszystkie pliki i deployuje `main`”.
- ❌ „Najlepsza z 8 prób to automatycznie wersja produkcyjna”.
- ❌ „Temperature=0 oznacza w pełni powtarzalny test”.
- ❌ „LLM-as-judge wystarczy jako jedyny scorer”.
- ❌ „Każdy kolejny release można testować na niezmienionym holdoucie bez konsekwencji”.
- ❌ „Zanim zrobię core, napiszę dashboard, kanban i system 12 subagentów”.
- ❌ „Nie potrzebujemy wersjonowania danych, bo mamy Git dla promptów”.

## 20.3. Kluczowa przewaga produktu

Nie należy próbować wygrać rynku przez hasło „sam poprawia prompty”. Silna przewaga byłaby w **wiarygodnym łańcuchu dowodów**: reproducible failures, editable harness, paired A/B, selection under constraints, sealed release i audit trail. To zbliża HEL do narzędzia CI/CD dla zachowania agentów, a nie zwykłego prompt optimizer.

## 20.4. Co mogłoby być pierwszym publicznym demo?

**Demo 1: Search agent self-improvement**

- Publiczny syntetyczny katalog produktów.
- Zestaw trudnych zapytań i przejrzyste golden labels.
- Ślad błędu broad category.
- Cztery propozycje zmian promptu/policy.
- Tournament z raportem deltas, cost i regresji.
- PR i krótkie nagranie pokazujące trace → patch → outcome.

**Demo 2: Coding agent harness evolution**

- Własny benchmark 10–30 małych zadań kodowania.
- Zmieniany harness, nie model.
- Izolowane kontenery + replay.
- Rzeczywiste, publicznie weryfikowalne wyniki przed/po.

---

# 21. Źródła i linki techniczne

## Badania naukowe

1. **Agentic Harness Engineering** — [arXiv:2604.25850](https://arxiv.org/abs/2604.25850). Trzy obserwowalności, iteracyjne ulepszanie harnessów.
2. **IntellAgent: A Multi-Agent Framework for Evaluating Conversational AI Systems** — [arXiv:2501.11067](https://arxiv.org/abs/2501.11067). Symulowanie rozmów i scenariusze.
3. **GEPA** — [repozytorium](https://github.com/gepa-ai/gepa). Reflection-based / Pareto-efficient optimization.
4. **VERSE** — [arXiv:2610.02616](https://arxiv.org/abs/2610.02616). Ewolucja narzędzi i procedur samego optymalizatora.
5. **Harmony Harness** — [arXiv:2610.15150](https://arxiv.org/abs/2610.15150). Wielokryterialna ewolucja i Pareto.
6. **Multi-Task Self-Evolving Harnesses** — [arXiv:2609.38372](https://arxiv.org/abs/2609.38372). Multi-domain solver/proposer z zamrożonym modelem.

## Plurai (materiały producenta)

7. [Plurai — strona główna](https://www.plurai.ai/).
8. [Plurai Simulation — dokumentacja](https://docs.plurai.ai/).
9. [How Plurai tests real agents in simulated worlds — 11 listopada 2026](https://www.plurai.ai/blog/how-plurai-tests-real-agents-in-simulated-worlds).
10. [Plurai FAQ](https://www.plurai.ai/faq).
11. [plurai-ai/intellagent](https://github.com/plurai-ai/intellagent) — Apache-2.0.
12. [plurai-ai/plurai-plugins](https://github.com/plurai-ai/plurai-plugins) — pluginy powiązane z ofertą Plurai.

## Tooling i infrastruktura

13. [OpenTelemetry GenAI Semantic Conventions](https://opentelemetry.io/docs/specs/semconv/gen-ai/).
14. [Langfuse — experiments](https://langfuse.com/docs/evaluation/experiments/experiments-via-sdk).
15. [Langfuse — datasets](https://langfuse.com/docs/evaluation/experiments/datasets).
16. [Harbor](https://github.com/harbor-framework/harbor) — ewaluacja coding agents i benchmarki kontenerowe.
17. [Temporal workflows](https://docs.temporal.io/workflows) — durable workflows i rozróżnienie historii wykonania.
18. [GitHub Actions](https://docs.github.com/en/actions) — automatyczna walidacja harness changes.
19. [Pydantic](https://docs.pydantic.dev/) — kontrakty i walidacja typów.
20. [FastAPI](https://fastapi.tiangolo.com/) — API.
21. [uv](https://docs.astral.sh/uv/) — środowiska i zależności Pythona.

### Zasady korzystania ze źródeł

- Dane o produkcie Plurai są opisem z dokumentacji producenta; nie stanowią przeprowadzonej przez nas weryfikacji jakości wdrożenia.
- Badania naukowe opisują specyficzne konfiguracje i benchmarki, więc raportowane procenty **nie są prognozą wyników HEL**.
- Rozwiązania architektoniczne HEL, progi release, wykresy, przykład SQL, manifesty i mockup dashboardu to **autorska propozycja projektowa**, nie część kodu Plurai.
- Licencja IntellAgent Apache-2.0 dotyczy publicznego repozytorium IntellAgent, a nie komercyjnego silnika Plurai Simulation.

---

# Ostateczna decyzja architektoniczna

**Najpierw** zbuduj: `Trace → Replay → Eval → Controlled Patch → Paired Comparison → Reviewable Release`.  
**Następnie** dodaj digital twin, generowanie scenariuszy i drugi adapter.  
**Na końcu** eksperymentuj z samodoskonaleniem optymalizatora.

> **North Star:** „Every harness change is a testable hypothesis; every release is supported by evidence.”

**Do przekazania agentowi na desktopie:** otwórz ten dokument w repozytorium, przeczytaj `§19`, zacznij od P0 i nie przechodź do P2, zanim P0–P1 nie mają działającego demo i testów. Wszystkie grafiki i pliki przykładowe powinny być dostępne obok Markdownu w tym samym rozpakowanym katalogu.

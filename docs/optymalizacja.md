# Optymalizacja własnego algorytmu

Własne kryteria możesz zdefiniować w Pythonie, nawet jeśli wynik algorytmu jest pojedynczą liczbą, wektorem, siatką terenu lub zbiorem widocznych obiektów. Funkcja `optimize` przyjmuje zbiór konfiguracji oraz funkcję, która dla każdej z nich zwraca słownik miar. Czas wywołania w milisekundach biblioteka dopisuje jako `time_ms`.

## Przykład

Poniższy przykład bada wpływ liczby kroków całkowania na czas i błąd. [Kompletny program](../examples/optimize.py) można uruchomić przez `python -m examples.optimize` lub `mpiexec -n 2 --bind-to none python -m examples.optimize --mpi`.

```python
from examples.optimize import evaluate
from hiphpclib import optimize

results = optimize(
    evaluate,
    [100, 500, 1000, 5000, 10000],
    objectives={"time_ms": "min", "error": "min"},
    limits={"error": 1e-7},
    warmup=1,
    repeats=5,
)

for result in results:
    if result.pareto:
        print(result.item, result.metrics)
```

Każdy wynik zawiera wejściową konfigurację `item`, nazwę hosta `host`, listę prób w krotce `trials`, mediany `metrics` oraz dwie flagi. `feasible` informuje o spełnieniu wszystkich ograniczeń, a `pareto` o przynależności do frontu Pareto wśród dopuszczalnych konfiguracji. Gdy żadna konfiguracja nie spełnia ograniczeń, wszystkie flagi są fałszywe.

## Jak dobrać miary

* Dla kosztu wybierz `"min"`, dla wielkości takich jak przepustowość lub jakość `"max"`. Podaj co najmniej jeden cel. Jeżeli liczy się wyłącznie czas przy dopuszczalnym błędzie, pozostaw w `objectives` sam czas i ustaw `limits={"error": 1e-7}`.
* Każdy limit jest górną granicą mediany miary. Taka reguła nie gwarantuje spełnienia warunku w każdej próbie. Do analizy skrajnych opóźnień wykorzystaj surowe dane w `trials`.
* Zwracaj ten sam zestaw nazw miar ze skończonymi wartościami liczbowymi w każdym wywołaniu. `time_ms` jest zarezerwowane. Zadbaj o synchronizację własnych obliczeń GPU przed powrotem funkcji.
* Funkcja pracuje na [niezależnych zadaniach](zadania.md). Wszystkie powtórzenia danej konfiguracji wykonuje ten sam proces. Parametry `workers`, `session` i `weights` działają jak w `map_tasks`. Czas obejmuje samo wywołanie funkcji wraz z wyznaczeniem zwracanych miar. Nie obejmuje przesyłania argumentów, uruchamiania puli procesów ani zbierania wyników.
* Jeżeli hosty mają różną wydajność, porównanie czasu wariantów przypisanych do różnych maszyn miesza wpływ sprzętu i algorytmu. Powtórz pomiar na tym samym węźle lub kontroluj przydział. Próby należy prowadzić przy porównywalnym obciążeniu.

`optimize` sprawdza każdą przekazaną konfigurację. Energia dla własnej funkcji wymaga zwrócenia rzeczywiście zmierzonej wartości, np. `energy_j`. Przypisywanie wspólnego odczytu energii całego węzła kilku równocześnie mierzonym zadaniom zawyża sumę. Dla eksperymentów graficznych polecenie `run` oferuje [obsługę liczników](energia.md), niezależną referencję, pomiary częściowe, strategie transferu oraz raporty. Opis zakresu tych pomiarów zawiera [metodyka](metodyka.md).

# Własne zadania obliczeniowe

Funkcja `map_tasks` przyjmuje funkcję Pythona i serię niezależnych danych wejściowych.
Zwraca listę wyników w kolejności danych. Możesz w ten sposób przetwarzać fragmenty
terenu, sprawdzać warianty algorytmu lub uruchamiać niezależne symulacje.
Do obliczeń w Pythonie wystarcza Python 3.11 lub nowszy. Tryb rozproszony wymaga
dodatkowo MPI i `mpi4py`.

## Pierwsze obliczenie

Plik [examples/tasks.py](../examples/tasks.py) pokazuje całkowanie metodą punktu
środkowego. Całka z funkcji `4 / (1 + x²)` na przedziale od 0 do 1 wynosi π.
Program dzieli przedział na 32 części i sumuje wyniki przez `math.fsum`.
Dzięki znanej wartości całki można od razu sprawdzić błąd bezwzględny.

Uruchom w katalogu projektu. Ostatnie polecenie zakłada instalację Open MPI.

```bash
python -m examples.tasks
python -m examples.tasks --workers 2
mpiexec -n 2 --bind-to none python -m examples.tasks --mpi --weights 1 3
```

W trzecim wywołaniu proces o randze 0 oblicza osiem części, a proces o randze 1
pozostałe 24. Przy pracy na dwóch komputerach wybierz hosty zgodnie
z [instrukcją klastra](klaster.md).

## Własna funkcja

Umieść funkcję na poziomie modułu. Przy wielu procesach każdy z nich musi móc
odnaleźć tę samą definicję. Poniższy przykład wyznacza energię sygnału w kolejnych
blokach próbek i sumuje wyniki w procesie głównym.

```python
import math

from hiphpclib import map_tasks


def signal_energy(samples):
    return math.fsum(value * value for value in samples)


if __name__ == "__main__":
    blocks = [[1.0, -2.0], [0.5, 0.5], [3.0, 0.0]]
    energies = map_tasks(signal_energy, blocks, workers=2)
    print(math.fsum(energies))  # 14.5
```

Do wykonania tego samego obliczenia przez MPI zachowaj definicję funkcji
i zastąp blok `if __name__ ...` następującym kodem.

```python
from hiphpclib.mpi import launch


def calculate(session):
    blocks = [[1.0, -2.0], [0.5, 0.5], [3.0, 0.0]]
    energies = map_tasks(signal_energy, blocks, session=session)
    print(math.fsum(energies))


if __name__ == "__main__":
    raise SystemExit(launch(calculate))
```

Po zapisaniu pliku jako `signal_blocks.py` w katalogu projektu uruchom
`mpiexec -n 2 python signal_blocks.py`. Tylko ranga 0 wywołuje `calculate`.
Każda ranga wykonuje przydzielone wywołania `signal_energy`.

## Dobór parametrów

| Parametr | Znaczenie |
| --- | --- |
| `workers=1` | Lokalne obliczenie w bieżącym procesie. Większa wartość uruchamia pulę procesów. |
| `session=session` | Uruchomienie przez MPI. Każda ranga wykonuje swój fragment kolejno. Pozostaw `workers=1`. |
| `weights=[1, 3]` | Względny przydział liczby zadań w kolejności rang. Podaj po jednej nieujemnej liczbie całkowitej na rangę. Przynajmniej jedna musi być dodatnia. |
| `weights=[0, 1, 1]` | Ranga 0 tylko koordynuje, pozostałe dwie dzielą pracę po równo z ewentualną różnicą jednego zadania. |

Wagi odnoszą się do liczby elementów, więc przy różnych kosztach obliczeń warto
przygotować bloki o zbliżonej pracochłonności. Podział jest statyczny. Każda
ranga otrzymuje przez `scatter` sąsiadujące elementy, a `gather` zwraca ich
wyniki koordynatorowi. Duże serie można dzielić na mniejsze wywołania
`map_tasks`, aby ograniczyć pamięć potrzebną na dane i ich serializację.

Wykonanie równoległe wymaga danych, funkcji i wyników obsługiwanych przez
`pickle`. Używaj zaufanego środowiska i tego samego kodu na wszystkich
komputerach. Ścieżka do pliku przekazana jako tekst musi być dostępna na
komputerze wykonującym zadanie. Możesz też przekazać zawartość pliku w danych.
Własna funkcja może uruchomić kod natywny lub GPU, jeśli zapewnisz obsługę
urządzenia i zależności na odpowiednich węzłach.

Zadania powinny działać samodzielnie. Unikaj operacji zbiorowych MPI wewnątrz
funkcji, ponieważ rangi mogą otrzymać różną liczbę wywołań. Gdy funkcja zgłosi
wyjątek w trybie MPI, koordynator zgłosi `RuntimeError` z numerem rangi i indeksem
zadania liczonym od zera. Inne rangi mogą już wykonać swoje zadania. Biblioteka
nie wycofuje zapisanych przez nie plików.

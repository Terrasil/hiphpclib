# Pomiar energii

`discover()` zwraca dostępne źródła i informacje diagnostyczne. Wybierz właściwe domeny dla badanego sprzętu. Za pomocą `create_meter` tworzysz obiekt z licznikami skumulowanej energii. Wartości zwracane przez `stop()` są różnicami w dżulach.

```python
from hiphpclib import create_meter, discover

print(discover())
meter = create_meter(["rapl:/sys/class/powercap/intel-rapl:0/energy_uj"])
print(meter.describe())
meter.start()
result = sum(i * i for i in range(5_000_000))
joules = meter.stop()
print(joules)
```

Dostosuj przykładową ścieżkę RAPL do wyniku rozpoznania. Obsługa obejmuje także `nvml:`, `amdsmi:`, `hwmon:` i `wall:`. Sterownik lub licznik musi być dostępny dla użytkownika. RAPL i hwmon zwracają skumulowane mikrodżule, a źródło `wall:` wymaga skumulowanych dżuli. Odczyt bez przyrostu powoduje błąd. Wydłuż serię, jeżeli zadanie jest krótsze od okresu aktualizacji czujnika.

W MPI otwieraj liczniki na odpowiadających im hostach. Licznik całego pakietu lub karty sumuj tylko raz, niezależnie od liczby procesów. Przed zakończeniem pomiaru upewnij się, że obliczenia asynchroniczne zostały zakończone. Nie dodawaj energii z gniazdka do energii mierzonej wewnątrz tego samego komputera.

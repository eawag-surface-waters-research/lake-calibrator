# Lake Calibrator

[![License: MIT][mit-by-shield]][mit-by] ![Python][python-by-shield]

Lake calibrator is a tool designed for automating the calibration of hydrodynamic lake models. The goal is to provide a consistent interface for a range of models and calibration frameworks.

#### Supported simulations

| Simulations          | Calibration Frameworks                             |
|----------------------|----------------------------------------------------|
| [Simstrat][simstrat] | [scipy.optimize.minimize][scipy] <br> [PEST][pest] |

## Installation
Clone the repository and install it manually:
```commandline
git clone git@github.com:eawag-surface-waters-research/lake-calibrator.git
cd lake-calibrator
pip install -r requirements.txt
```
It is suggested to install the python packages in a virtual environment

## Usage

### Command line

```commandline
python src/calibrate.py <path>
```
Where **path** is the path of the input arguments file.
**path** should either be absolute or relative to the directory from which you run the script.

For example:
```commandline
python src/calibrate.py args/simstrat_pest_example.json
```

### Script

```python
from calibrate import calibrator

arguments = {...}

results = calibrate(arguments)
```
### Arguments

Example argument dictionary's can be seen in the `args` folder.

| Argument              | Description                                                                                        | Example                                                                                                                                                                     |
|-----------------------|----------------------------------------------------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| simulation_folder     | Path to simulation folder that contains the input files for running the simulation                 | ```/path/lake_name```                                                                                                                                                       |
| calibration_folder    | Path to location for calibration file generation                                                   | ```runs/lake_name```                                                                                                                                                        |
| observations          | List of dictionaries describing observation files (see below for more info on files)               | ```[{"file": "observations/lake_name/temperature.csv","parameter": "temperature","unit": "degC","start": "1982-01-01T01:00:00+00:00","end": "2022-01-01T01:00:00+00:00"}]``` |
| simulation            | Simulation software name                                                                           | ```simstrat```                                                                                                                                                              |
| execute               | Simulation execution command where {calibration_folder} will be replaced by the calibration folder | ```docker run --rm --user $(id -u):$(id -g) -v {calibration_folder}:/simstrat/run eawag/simstrat:3.0.4 Settings.par```                                                      |
| parameters            | List of dictionaries describing parameters to optimize                                             | ```[{"name": "a_seiche", "initial":  2.0e-5, "min": 1e-5, "max": 0.5}, {"name": "p_absorb", "initial":  1.49916053, "min": 0.5, "max": 1.5}]```                             |
| calibration_framework | Calibration framework name                                                                         | ```scipy```                                                                                                                                                                 |
| calibration_options   | Parameters for the calibration                                                                     | See example argument files                                                                                                                                                  |

### PEST options

Optional keys for PEST (`"calibration_framework": "PEST"`):

- Per parameter `"transform": "log"` (default `"none"`): PEST and CMA-ES work on the logarithm of the parameter. Useful for
  parameters whose range covers several orders of magnitude (e.g. `a_seiche` 1e-5 to 0.5). Log-transformed parameters
  are always factor-limited.
- `"cmaes"` in `calibration_options`: a global search with CMA-ES (Covariance Matrix
  Adaptation Evolution Strategy, `cmaes_hp` of the PEST suite) before PEST. CMA-ES samples a population of parameter
  sets per generation from a multivariate normal distribution, ranks them by the objective function and moves the
  distribution (mean, covariance and step size) towards the best sets. It stops when the best objective function
  improved by less than `stop_relative` over `stop_generations` generations, or after `max_generations`. PEST then
  starts from the best parameters found and refines them locally. The CMA-ES output files are kept in `cmaes/` in the
  calibration folder. CMA-ES and PEST use the same agents. Without docker, `local_compilation_agent` must be
  compatible with `cmaes_hp` (same PEST version; `pest_hp` of the same version also works as agent).
- `"docker_image"` in `calibration_options` (default `eawag/pest_hp:18.0.0`): PEST image used with docker.

```json
"calibration_options": {
    ...
    "docker": false,
    "local_compilation_pest": "/path/pest_hp",
    "local_compilation_agent": "/path/pest_hp",
    "cmaes": {"executable": "/path/cmaes_hp", "population": 12, "max_generations": 30,
              "stop_relative": 0.005, "stop_generations": 3, "seed": 1}
}
```

The values shown are the defaults; `executable` (path of `cmaes_hp`) is only needed without docker. The CMA-ES phase
uses the port `port + 1` (key `port` in `cmaes` to change it). The population should be a multiple of the number of
agents.

`cmaes_hp` asks its settings interactively. The lake-calibrator writes the answers to `cmaes.in` in the calibration
folder (without docker they are passed on stdin). With docker, the image is started with the additional option
`-m cmaes` (`... -f pest -a <agents> -p <port + 1> -m cmaes`) and must then start
`cmaes_hp pest /H :<port> < /pest/calibrate/cmaes.in` as master instead of `pest_hp` (agents as for PEST).

### Regularisation (PEST, optional)

With many parameters (e.g. a coupled biogeochemical model), several parameters or parameter combinations are often not
informed by the observations. Without regularisation PEST then moves them to arbitrary values or to their bounds. Both
options below are optional; without them `pest.pst` is unchanged.

- `"svd"` in `calibration_options`: truncated singular value decomposition. In each PEST iteration only parameter
  combinations that are informed by the observations are adjusted. No additional model runs.
  `{"maxsing": <number of parameters>, "eigthresh": 5e-7}` (defaults; `{}` uses them).
- `"regularization"` in `calibration_options`: Tikhonov preferred-value regularisation (PEST regularisation mode). Each
  parameter gets a prior information equation "parameter = preferred value". PEST searches the parameter set closest
  to the preferred values whose measurement objective function does not exceed the target `phimlim`.
  - `phimlim`: target measurement objective function (sum of squared weighted residuals), or
  - `phimlim_factor`: target relative to the best objective function found by CMA-ES (needs `"cmaes"`), e.g. `1.1`
    = up to 10 % higher phi (about 5 % higher RMSE) than the best fit, in exchange for more plausible parameters.
  - optional: `phimaccept_factor` (1.05), `fracphim`, `wfinit` (1), `wfmin` (1e-10), `wfmax` (1e10), `wffac` (1.3),
    `wftol` (0.01), `iregadj` (1), `regcontinue` (true: keep going when the starting fit is already below
    `phimlim`, e.g. after CMA-ES; false stops PEST at once in that case), see the PEST manual.
  - Per parameter (optional): `"preferred"` (default: `initial`) and `"preferred_sd"` (default: a quarter of the range
    `max - min`, in log10 units for `"transform": "log"`). The weight of each equation is `1 / preferred_sd`, so
    parameters with a well-known value can be held closer to it.

  CMA-ES (if used) searches the best fit without regularisation; PEST then starts from that point and pulls the
  parameters back towards the preferred values as far as `phimlim` allows. The RMSE in the results only contains the
  observations, not the prior information equations.

```json
"parameters": [
    {"name": "a_seiche", "initial": 0.001, "min": 1e-5, "max": 0.1, "transform": "log"},
    {"name": "kc_det", "initial": 0.0036, "min": 0.002, "max": 0.01, "preferred_sd": 0.001}
],
"calibration_options": {
    ...
    "cmaes": {"executable": "/path/cmaes_hp"},
    "svd": {},
    "regularization": {"phimlim_factor": 1.1}
}
```

### Observations

Observation files should be csv files with the following structure:

| time                      | depth | latitude | longitude | value | weight |
|---------------------------|-------|----------|-----------|-------|--------|
| 2024-08-12T22:27:54+00:00 | 1.6   | 46.5     | 6.67      | 18.3  | 1      |
| 2024-08-12T23:27:54+00:00 | 8.4   | 46.5     | 6.67      | 8.5   | 1      |

- Time values should be ISO 8601 with timezone information.
- The values should all have the same units. 
- There should be one file per lake and per parameter, e.g. lake_name/temperature.csv, lake_name/secchi.csv

Observation frequency both in time and in depth can have a large impact on calibration results. A disproportionate 
amount of observations in a given season or at a given depth will bias the calibration. This can be handled by 
down sampling the observation to specific time intervals e.g. monthly and fixed depth values e.g. 1, 2, 5, 20 or by 
adjusting the weight given to each observation. This should be done prior to producing the observation files.

## License
This package is licensed under the MIT License.

## Acknowledgments
This package is based on existing projects for calibrating 1D lake models from the Applied System Analysis group at Eawag.


[mit-by]: https://opensource.org/licenses/MIT
[mit-by-shield]: https://img.shields.io/badge/License-MIT-g.svg
[python-by-shield]: https://img.shields.io/badge/Python-3.9-g
[simstrat]: https://github.com/Eawag-AppliedSystemAnalysis/Simstrat
[scipy]: https://docs.scipy.org/doc/scipy/reference/generated/scipy.optimize.minimize.html
[pest]: https://pesthomepage.org/
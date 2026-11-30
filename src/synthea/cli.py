"""
Command-line interface for Synthea.

This module provides the main entry point for running Synthea from the command line.
"""

import click
import sys
from pathlib import Path
from datetime import datetime
from typing import Optional

from synthea.engine.generator import Generator, GeneratorOptions
from synthea.helpers.config import Config
from synthea.engine.module import Module


class _ProfileCode(click.ParamType):
    name = 'profile'

    def convert(self, value, param, ctx):
        from synthea.export import profiles

        wanted = str(value).strip().lower()
        known = [p.code.strip().lower() for p in profiles.available()]
        if wanted not in known:
            self.fail(f"Unknown export profile {value!r}. Available: {', '.join(known)}", param, ctx)
        return wanted


def list_available_profiles():
    from synthea.export import profiles

    installed = profiles.available()
    click.echo(f'{len(installed)} export profile(s) installed:')
    for profile in installed:
        click.echo(f'  {profile.code:<16s} {profile.name}')
    click.echo(f"Profiles are discovered through '{profiles.ENTRY_POINT_GROUP}'.")
    click.echo('Select one with --profile or exporter.fhir.profile.')


@click.command()
@click.option('-p', '--population', type=int, default=1,
              help='Number of patients to generate')
@click.option('-s', '--seed', type=int, default=None,
              help='Seed for random number generator')
@click.option('--clinician-seed', type=int, default=None,
              help='Seed for clinician random number generator')
@click.option('-g', '--gender', type=click.Choice(['M', 'F'], case_sensitive=False),
              help='Gender of generated patients')
@click.option('-a', '--age', type=str, default=None,
              help='Age range (e.g., "20-40")')
@click.option('-m', '--module', type=str, multiple=True,
              help='Specific modules to run (can be specified multiple times)')
@click.option('-c', '--config', type=click.Path(exists=True),
              help='Path to configuration file')
@click.option('-d', '--modules-dir', type=click.Path(exists=True),
              help='Path to modules directory')
@click.option('-o', '--output-dir', '--output', type=click.Path(),
              help='Output directory for generated files')
@click.option('-r', '--reference-date', type=str,
              help='Reference date (YYYYMMDD format)')
@click.option('--state', type=str, default=None,
              help='State to generate patients for')
@click.option('--city', type=str, default=None,
              help='City to generate patients for')
@click.option('--threads', type=int, default=1,
              help='Number of threads to use for generation')
@click.option('--log-level', type=click.Choice(['debug', 'info', 'warning', 'error']),
              default='info', help='Logging level')
@click.option('--only-dead', is_flag=True,
              help='Only generate deceased patients')
@click.option('--keep-patients', type=click.Path(),
              help='Path to file with patient IDs to keep')
@click.option('--overflow', type=int, default=0,
              help='Overflow population')
@click.option('--graphviz', type=str,
              help='Generate Graphviz visualization for specified module')
@click.option('--locale', type=str, default=None,
              help='Locale pack to generate for (default: us)')
@click.option('--profile', 'export_profile',
              type=_ProfileCode(),
              default=None,
              help="FHIR export profile (default: the locale pack's); see --list-profiles")
@click.option('--genomics', is_flag=True,
              help='Also write the synthetic genomics/oncology pack (GO-61) to '
                   '<output>/genomics-oncology-pack/')
@click.option('--genomics-cohort', is_flag=True,
              help='Implies --genomics, and enriches lung and colorectal cancer incidence '
                   'so the pack covers all four families (opt-in; see cohort_patches.yaml)')
@click.option('--regenerate-reference', is_flag=True,
              help='Accept a changed curated variant table when regenerating the reference pack')
@click.option('--list-locales', is_flag=True,
              help='List the installed locale packs')
@click.option('--list-profiles', is_flag=True,
              help='List the installed FHIR export profiles')
@click.option('--no-report', is_flag=True, help='Disable the population report')
@click.option('--targets', type=click.Path(exists=True, dir_okay=False),
              help='YAML population metric bounds; a missed target fails the run')
@click.option('--calibration-overlay', type=click.Path(exists=True, dir_okay=False),
              help='Apply a versioned, bounded module-parameter overlay')
@click.option('--fhir-url', type=str, help='Post one transaction per patient to a FHIR server')
@click.option('--list-modules', is_flag=True,
              help='List all available modules')
@click.option('--version', is_flag=True,
              help='Show version information')
@click.argument('location', nargs=-1)
def main(population, seed, clinician_seed, gender, age, module, config, modules_dir,
         output_dir, reference_date, state, city, threads, log_level, only_dead,
         keep_patients, overflow, graphviz, locale, export_profile,
         genomics, genomics_cohort, regenerate_reference, list_locales, list_profiles, list_modules, version,
         location, no_report, targets, fhir_url, calibration_overlay):
    """
    Synthea Patient Generator
    
    Generate synthetic patient data and health records.
    
    Examples:
    
        synthea -p 100
        
        synthea -p 1000 Massachusetts Boston
        
        synthea -s 12345 -p 50 --state California
        
        synthea -p 100 --locale us
    """
    
    # Handle version flag
    if version:
        from synthea import __version__
        click.echo(f"Synthea Python v{__version__}")
        sys.exit(0)
    
    if list_profiles:
        list_available_profiles()
        return

    # Handle list locales flag
    if list_locales:
        list_available_locales()
        sys.exit(0)

    # Handle list modules flag
    if list_modules:
        list_available_modules(modules_dir)
        sys.exit(0)
    
    # Handle graphviz flag
    if graphviz:
        generate_graphviz(graphviz, modules_dir)
        sys.exit(0)
    
    # Parse location arguments
    if location:
        if len(location) >= 1:
            state = location[0]
        if len(location) >= 2:
            city = location[1]
    
    # Create generator options
    options = GeneratorOptions()
    options.population_size = population
    options.seed = seed
    options.clinician_seed = clinician_seed
    options.gender = gender
    options.state = state
    options.city = city
    options.threads = threads
    options.only_dead_patients = only_dead
    options.overflow_population = overflow
    # Accepted since 1.5 and never applied: only `generate.locale` worked.
    options.locale = locale
    
    # Parse age range
    if age:
        if '-' in age:
            min_age, max_age = age.split('-')
            options.min_age = int(min_age)
            options.max_age = int(max_age)
        else:
            options.min_age = int(age)
            options.max_age = int(age)
    
    # Parse reference date
    if reference_date:
        try:
            options.reference_date = datetime.strptime(reference_date, '%Y%m%d')
        except ValueError:
            click.echo(f"Error: Invalid date format '{reference_date}'. Use YYYYMMDD.", err=True)
            sys.exit(1)
    
    if keep_patients:
        options.keep_patients_path = keep_patients
    
    # Load configuration
    config_obj = Config()
    if config:
        config_obj.load(config)
    else:
        config_obj.load()  # Load default
    
    # Override with command-line settings
    if output_dir:
        config_obj.set('exporter.baseDirectory', output_dir)
    if no_report:
        config_obj.set('exporter.report.export', False)
    if targets:
        config_obj.set('exporter.report.targets', targets)
    if calibration_overlay:
        config_obj.set('generate.calibration.overlay', calibration_overlay)
    if modules_dir:
        config_obj.set('generate.modules.directory', modules_dir)
    if fhir_url:
        config_obj.set('exporter.fhir.server_url', fhir_url)
        config_obj.set('exporter.fhir.server_fail_on_error', True)

    if export_profile:
        config_obj.set('exporter.fhir.profile', export_profile)

    if genomics or genomics_cohort:
        config_obj.set('exporter.genomics.export', True)
    if genomics_cohort:
        from synthea.helpers.resources import resource_path
        config_obj.set('generate.module_patches',
                       str(resource_path('genomics') / 'cohort_patches.yaml'))
    if regenerate_reference:
        config_obj.set('exporter.genomics.regenerate_reference', True)
    
    if module:
        config_obj.set('generate.modules.enabled', ','.join(module))
    
    # Create and run generator
    click.echo("=" * 50)
    click.echo("Synthea Patient Generator")
    click.echo("=" * 50)
    click.echo(f"Population: {options.population_size}")
    if options.seed:
        click.echo(f"Seed: {options.seed}")
    if state:
        click.echo(f"Location: {state}" + (f", {city}" if city else ""))
    click.echo("")
    
    try:
        generator = Generator(options, config=config_obj)

        generator.run()
        
    except KeyboardInterrupt:
        click.echo("\nGeneration interrupted by user.", err=True)
        sys.exit(1)
    except Exception as e:
        click.echo(f"Error: {e}", err=True)
        if log_level == 'debug':
            import traceback
            traceback.print_exc()
        sys.exit(1)


def list_available_modules(modules_dir: Optional[str] = None):
    """List all available modules."""
    click.echo("Available Modules:")
    click.echo("-" * 30)
    
    # Load modules
    if modules_dir:
        modules = Module.load_modules(modules_dir)
    else:
        modules = Module.load_modules()
    
    # Get all module names
    module_names = Module.get_all_modules()
    
    # Group by type
    core_modules = []
    disease_modules = []
    
    for name in sorted(module_names):
        if name in ['lifecycle', 'encounter', 'health_insurance', 'death', 'quality_of_life']:
            core_modules.append(name)
        else:
            disease_modules.append(name)
    
    if core_modules:
        click.echo("\nCore Modules:")
        for name in core_modules:
            click.echo(f"  - {name}")
    
    if disease_modules:
        click.echo("\nDisease/Condition Modules:")
        for name in disease_modules:
            click.echo(f"  - {name}")
    
    click.echo(f"\nTotal: {len(module_names)} modules")


def generate_graphviz(module_name: str, modules_dir: Optional[str] = None):
    """Generate Graphviz visualization for a module."""
    click.echo(f"Generating Graphviz for module: {module_name}")
    
    # Load modules
    if modules_dir:
        Module.load_modules(modules_dir)
    else:
        Module.load_modules()
    
    # Get the module
    module = Module.get_module(module_name)
    if not module:
        click.echo(f"Error: Module '{module_name}' not found.", err=True)
        sys.exit(1)
    
    # Generate DOT format
    dot = generate_module_dot(module)
    
    # Write to file
    output_file = f"{module_name}.dot"
    with open(output_file, 'w') as f:
        f.write(dot)
    
    click.echo(f"Graphviz DOT file written to: {output_file}")
    click.echo(f"To generate image: dot -Tpng {output_file} -o {module_name}.png")


def generate_module_dot(module: Module) -> str:
    """Generate DOT format for a module."""
    lines = []
    lines.append("digraph G {")
    lines.append('  rankdir=TB;')
    lines.append('  node [shape=box];')
    
    # Add states
    for state_name, state in module.states.items():
        state_type = state.definition.get('type', 'Simple')
        
        # Style based on state type
        if state_type == 'Initial':
            style = 'style=filled,fillcolor=green'
        elif state_type == 'Terminal':
            style = 'style=filled,fillcolor=red'
        elif state_type == 'Encounter':
            style = 'style=filled,fillcolor=lightblue'
        elif state_type == 'ConditionOnset':
            style = 'style=filled,fillcolor=yellow'
        else:
            style = ''
        
        label = f"{state_name}\\n[{state_type}]"
        lines.append(f'  "{state_name}" [label="{label}"{", " + style if style else ""}];')
    
    # Add transitions
    for state_name, state in module.states.items():
        transitions = module._get_possible_transitions(state.definition)
        for target in transitions:
            if target and target in module.states:
                lines.append(f'  "{state_name}" -> "{target}";')
    
    lines.append("}")
    
    return '\n'.join(lines)


@click.command('fetch-data')
@click.argument('datasets', nargs=-1)
@click.option('--list', 'show_list', is_flag=True,
              help='Show the optional datasets and whether they are present')
@click.option('--revision', default='master',
              help='Upstream revision to fetch from')
def fetch_data(datasets, show_list, revision):
    """Download optional reference data.

    Four upstream datasets are too large to bundle for data most runs never
    touch. They are downloaded into a local cache on request; loaders look
    there first and fall back to the bundled resources, so a run works without
    them and improves with them.

    Nothing is downloaded implicitly: generating patients never reaches the
    network.

    \b
    Examples:
        synthea fetch-data --list
        synthea fetch-data
        synthea fetch-data demographics facilities
    """
    from synthea.helpers import optional_data

    if show_list:
        click.echo(f"Cache: {optional_data.cache_dir()}")
        click.echo("")
        for name, available, size, purpose in optional_data.status():
            mark = "present" if available else "not fetched"
            click.echo(f"  {name:22s} {size/1024/1024:6.1f} MB  [{mark}]")
            for line in _wrap(purpose, 74):
                click.echo(f"      {line}")
            click.echo("")
        return

    try:
        written = optional_data.fetch(
            datasets or None, revision=revision, progress=click.echo)
    except ValueError as error:
        click.echo(f"Error: {error}", err=True)
        sys.exit(1)
    except Exception as error:
        click.echo(f"Error: download failed: {error}", err=True)
        sys.exit(1)

    if written:
        click.echo(f"\nFetched {len(written)} file(s) into "
                   f"{optional_data.cache_dir()}")
    else:
        click.echo("Everything requested is already present.")


def _wrap(text: str, width: int):
    """Wrap text to a width, for the dataset listing."""
    import textwrap
    return textwrap.wrap(text, width)


class _GenerateByDefault(click.Group):
    """A group whose default command is generation.

    `synthea` has always been a single command: `synthea -p 100`,
    `synthea --version`, `synthea Massachusetts Boston`. Turning it into a
    plain group would break every one of those, so anything that is not a
    known sub-command is handed to the generator instead.
    """

    def parse_args(self, ctx, args):
        if args and args[0] not in self.commands:
            args = ['generate'] + list(args)
        elif not args:
            args = ['generate']
        return super().parse_args(ctx, args)

    def format_help(self, ctx, formatter):
        # Show the generator's own options, since that is what most people
        # invoke, then list the sub-commands.
        main.format_help(ctx, formatter)
        formatter.write_paragraph()
        with formatter.section('Commands'):
            formatter.write_dl([
                (name, (command.get_short_help_str() or ''))
                for name, command in sorted(self.commands.items())
                if name != 'generate'
            ])


@click.group(cls=_GenerateByDefault)
def cli():
    """Synthea Patient Generator."""


cli.add_command(main, name='generate')
cli.add_command(fetch_data)


@cli.command('calibrate')
@click.option('--targets', required=True, type=click.Path(exists=True, dir_okay=False))
@click.option('--modules', required=True, help='Comma-separated simulation modules; diabetes includes disease and care modules.')
@click.option('--parameters', default=None, help='Comma-separated module.parameter names; default: all declared parameters.')
@click.option('--initial-overlay', type=click.Path(exists=True, dir_okay=False))
@click.option('-o', '--output-dir', required=True, type=click.Path(file_okay=False))
@click.option('-p', '--population', type=click.IntRange(min=1), default=200, show_default=True)
@click.option('--validation-population', type=click.IntRange(min=1), default=None)
@click.option('--evaluations', type=click.IntRange(min=1), default=40, show_default=True)
@click.option('-s', '--seed', type=int, default=56, show_default=True)
@click.option('--validation-seed', type=int, default=None)
@click.option('-r', '--reference-date', required=True, type=click.DateTime(formats=['%Y%m%d']))
@click.option('--locale', default='us', show_default=True)
@click.option('-a', '--age', default='18-90', show_default=True)
@click.option('--threads', type=click.IntRange(min=1), default=1, show_default=True)
@click.option('-c', '--config', type=click.Path(exists=True, dir_okay=False))
@click.option('-d', '--modules-dir', type=click.Path(exists=True, file_okay=False))
def calibrate_command(targets, modules, parameters, initial_overlay, output_dir, population,
                      validation_population, evaluations, seed, validation_seed, reference_date,
                      locale, age, threads, config, modules_dir):
    """Fit declared parameters and validate on a separate seeded cohort."""
    from synthea.engine.calibrate import calibrate
    options = GeneratorOptions()
    options.seed, options.population_size = seed, population
    options.reference_date, options.reference_date_explicit = reference_date, True
    options.locale, options.threads = locale, threads
    try:
        parts = [int(value) for value in age.split('-')]
        options.min_age, options.max_age = (parts * 2 if len(parts) == 1 else parts)
        if not 0 <= options.min_age <= options.max_age <= 149:
            raise ValueError()
    except ValueError:
        raise click.BadParameter('Use an age or increasing range between 0 and 149.', param_hint='--age')
    settings = Config()
    settings.load(config)
    if modules_dir:
        settings.set('generate.modules.directory', modules_dir)
    split = lambda value: [part.strip() for part in value.split(',') if part.strip()]
    def progress(iteration, distance, worst):
        click.echo(f'Evaluation {iteration}: mean squared normalized distance {distance:.6g}; worst target {worst:.4g} tolerances')
    try:
        report = calibrate(targets, split(modules), output_dir, options, settings,
                           evaluations=evaluations, parameters=split(parameters) if parameters else None,
                           initial_overlay=initial_overlay, validation_seed=validation_seed,
                           validation_population=validation_population, progress=progress)
    except (ValueError, OSError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"{report['status']}: {output_dir}/report.json")
    if report['status'] != 'converged':
        raise click.exceptions.Exit(1)


@cli.command('regenerate')
@click.argument('manifest', type=click.Path(exists=True, dir_okay=False))
@click.option('-o', '--output-dir', type=click.Path(), default=None,
              help='New output directory (default: <original-directory>-regenerated).')
@click.option('--threads', type=click.IntRange(min=1), default=None,
              help='Override worker count without changing the recorded dataset recipe.')
def regenerate_command(manifest, output_dir, threads):
    """Reproduce a dataset and verify every output checksum."""
    from synthea.export.dataset_manifest import regenerate, ManifestError
    source = Path(manifest).resolve()
    target = output_dir or str(source.parent.with_name(source.parent.name + '-regenerated'))
    try:
        identifier = regenerate(source, target, threads=threads)
    except (ManifestError, OSError, KeyError, TypeError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(f'Verified {identifier}\nRegenerated dataset: {target}')


@cli.command('cite')
@click.argument('manifest', type=click.Path(exists=True, dir_okay=False))
@click.option('--doi', default=None, help='Include an already registered DOI in the citation.')
@click.option('--register-doi', default=None, metavar='PROVIDER',
              help='Explicitly invoke an installed synthea.doi_registrars plugin.')
def cite_command(manifest, doi, register_doi):
    """Print a versioned, content-addressed dataset citation."""
    from synthea.export.dataset_manifest import citation, ManifestError
    if doi and register_doi:
        raise click.UsageError('Use either --doi or --register-doi.')
    try:
        click.echo(citation(manifest, doi=doi, registrar=register_doi))
    except (ManifestError, OSError, KeyError, TypeError) as error:
        raise click.ClickException(str(error)) from error


@cli.command('validate')
@click.argument('output_dir', type=click.Path(exists=True, file_okay=False))
@click.option('--locale', default=None, help='Locale pack (inferred from the dataset manifest when available).')
@click.option('--rules', 'rules_files', multiple=True, type=click.Path(exists=True, dir_okay=False), help='Append YAML rules; duplicate IDs are rejected.')
@click.option('--input-format', type=click.Choice(['auto', 'bundles', 'bulk']), default='auto')
@click.option('--report', type=click.Path(), default=None, help='Write JSON outside the input directory; otherwise print JSON.')
@click.option('--max-findings', type=click.IntRange(min=0), default=1000, show_default=True)
@click.option('--require-patients', type=click.IntRange(min=1), default=None)
@click.option('--fail-on-warning', is_flag=True, help='Also return a failure exit code for review warnings.')
def validate_command(output_dir, locale, rules_files, input_format, report, max_findings, require_patients, fail_on_warning):
    """Check exported FHIR records for data errors and clinical review findings."""
    import json
    from synthea.export.plausibility import validate_directory
    root = Path(output_dir).resolve()
    destination = Path(report).resolve() if report else None
    if destination and (destination == root or root in destination.parents):
        raise click.UsageError('Write the validation report outside the input dataset.')
    try:
        result = validate_directory(root, locale, rules_files, input_format, max_findings, require_patients)
        payload = json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False) + '\n'
        if destination:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open('w', encoding='utf-8', newline='\n') as stream:
                stream.write(payload)
            click.echo(f"{result['status']}: {result['patients']} patients; {result['errors']} errors; {result['warnings']} warnings. Report: {destination}")
        else:
            click.echo(payload, nl=False)
    except (ValueError, OSError) as error:
        raise click.ClickException(str(error)) from error
    if result['errors'] or (fail_on_warning and result['warnings']):
        raise click.exceptions.Exit(1)


def list_available_locales():
    """Print the installed locale packs."""
    from synthea import locale as locale_registry

    packs = locale_registry.available()
    if not packs:
        click.echo("No locale packs are installed.")
        return

    click.echo(f"{len(packs)} locale pack(s) installed:")
    click.echo()
    for code, pack in packs:
        default = '  (default)' if code == locale_registry.DEFAULT_LOCALE else ''
        click.echo(f"  {code:<8} {pack.name}{default}")
        click.echo(f"           country {pack.country_code}, "
                   f"language {pack.language}, currency {pack.currency}")
        codes = ', '.join(s.type_code for s in pack.identifiers) or 'none'
        click.echo(f"           profile {pack.export_profile}, "
                   f"identifiers: {codes}")
    click.echo()
    click.echo(
        "Packs are discovered through the 'synthea.locales' entry point, "
        "so one can ship as a separate package.")
    click.echo("Select one with --locale or generate.locale.")


if __name__ == '__main__':
    cli()

# Remeha Home integration for Home Assistant
This integration lets you control your Remeha Home thermostats from Home Assistant.

**Before using this integration, make sure you have set up your thermostat in the [Remeha Home](https://play.google.com/store/apps/details?id=com.bdrthermea.application.remeha) app.**
If you are unable to use the Remeha Home app for your thermostat, this integration will not work.

There have been reports by users that this intergration will also work for Baxi, De Dietrich, and Brötje systems (and possibly other BDR Thermea products).
You can simply log in using the credentials that you would use in the respective apps.

## About this fork
This is an enhanced fork of [msvisser/remeha_home](https://github.com/msvisser/remeha_home).
It uses the same integration domain (`remeha_home`), so it replaces the original integration; the two cannot be installed side by side.

The new features were tested with a De Dietrich Alezio S heat pump (EHC-04 controller, Smart TC° RU2 thermostat).

### What's new compared to the original integration
- **Hot water control**: a [water heater](https://www.home-assistant.io/integrations/water_heater/) entity with schedule, comfort, eco and boost modes, plus number entities for the comfort and reduced setpoints.
- **Hot water boost that works on heat pumps**: an emulated boost with a configurable duration, next to the native boost of the API. See [Hot water boost](#hot-water-boost).
- **Heating curve**: set the slope and base setpoint of each climate zone from Home Assistant.
- **Pre-heat**: switch pre-heat on or off and see when it is active.
- **More sensors**: hot water mode, target setpoint, schedule and boost end time; appliance error status, thermal mode, operating mode and connection status. The hot water status sensor is now enabled by default.
- **Fixes for current Home Assistant versions**: removed deprecated APIs (connection class, non-native temperature properties, `via_device`), timestamp sensors keep the right time zone, and a slow consumption API no longer delays updates.

New features are marked with 🆕 in the list below.

## Current features
- All climate zones are exposed as [climate](https://www.home-assistant.io/integrations/climate/) entities with:
    - The following modes:
        - Auto mode: the thermostat will follow the clock program.
        If the target temperature is changed, it will temporarily override the clock program until the next target temperature change in the schedule.
        - Heat mode: the thermostat will be set to manual mode and continuously hold the set temperature.
        - Off mode: the thermostat is disabled.
    - Three presets for the three clock programs available in the Remeha Home app.
    When a preset is selected, the integration will automatically switch the climate zone to auto mode to make sure the preset is applied.
- Each climate zone also exposes the following sensors/switches:
    - The next schedule setpoint
    - The time at which the next schedule setpoint gets activated
    - The current schedule setpoint
    - Switch to control fireplace mode
    - 🆕 Heating curve slope and base setpoint (number entities, if the appliance supports a heating curve)
    - 🆕 Maximum flow temperature of the heating curve (diagnostic sensor)
    - 🆕 Pre-heat switch and a pre-heat active sensor (if the appliance supports pre-heat)
- 🆕 Each hot water zone is exposed as a [water heater](https://www.home-assistant.io/integrations/water_heater/) entity with:
    - The following operation modes:
        - Schedule: follow the hot water clock program.
        - Comfort: continuously hold the comfort setpoint.
        - Eco: anti-frost only (shown as `Off` in the API) with the reduced setpoint.
        - Boost: heat the water once to the comfort setpoint, see [Hot water boost](#hot-water-boost).
    - The target temperature of the selected mode.
- Each hot water zone also exposes the following entities:
    - The water temperature
    - The hot water status (idle, producing heat, ...), 🆕 now enabled by default
    - 🆕 The zone mode, the target setpoint, and the next switch time and activity of the schedule
    - 🆕 The boost end time (while a boost is active)
    - 🆕 Comfort and reduced setpoints (number entities)
    - 🆕 Switch to start and stop a hot water boost
- Each appliance exposes the following sensors:
    - The water pressure
    - The outdoor temperature (from the appliance and from the cloud)
    - Energy consumed and delivered for heating, hot water and cooling (if the appliance reports it)
    - 🆕 Error status, active thermal mode, operating mode and connection status

Entities are only created when the appliance reports the matching data, so not every system shows all of them.

## Hot water boost
A boost heats the hot water once to the comfort setpoint and then returns to the previous mode.
There are two boost methods, which you can choose under **Settings > Devices & services > Remeha Home > Configure**:

- **Emulated** (default for heat pumps): the integration switches the hot water zone to comfort mode.
When the water reaches the comfort setpoint, the boost duration runs out, or you switch the boost off, it switches back to the previous mode (schedule or eco).
The boost survives a restart of Home Assistant.
If you change the hot water mode in the app or on the thermostat during a boost, the boost ends and the integration leaves your new mode alone.
- **Native** (default for other appliances): the integration uses the boost function of the Remeha Home API.
On some heat pumps (for example the De Dietrich Alezio S) the API accepts the boost but the appliance does not start heating the water; use the emulated method there.

The boost duration can be set from 5 to 240 minutes (default 60).
Heat pumps heat the water slowly, so allow enough time.

## Installation

### Install with the Home Assistant Marketplace or HACS (recommended)
1. If the original Remeha Home integration is installed from the Marketplace or HACS, uninstall it first: two repositories cannot install the same integration.
To keep your existing entities, follow [Switch from the original integration](#switch-from-the-original-integration-and-keep-your-entities).
1. Add `https://github.com/termitt64/msvisser-remeha_home` as a custom repository of type **Integration**.
In the Marketplace (Home Assistant 2026.11 and later), go to **Settings > Marketplace** and select **Add from link**.
1. Search for **Remeha Home [enhanced]** and click `Install`
1. Restart Home Assistant
1. See [Setup](#setup)

### Switch from the original integration and keep your entities
This fork uses the same domain and the same entity unique IDs as the original integration,
so your existing devices, entities, history and settings (names, areas, disabled entities) carry over,
and automations keep working. The new entities are added next to them.

1. Make a backup of Home Assistant.
1. **Do not** delete the Remeha Home integration under **Settings > Devices & services**.
1. In HACS, uninstall the original **Remeha Home** repository.
This only removes its files; the integration stays set up and keeps running until the restart.
If a dialog offers to remove the Remeha Home integration or its entities, decline it.
1. Add this fork as a custom repository and install **Remeha Home [enhanced]**, as described above.
1. Restart Home Assistant.

Do it in this order: both repositories install into the same `custom_components/remeha_home` folder,
so uninstalling the original *after* installing the fork would delete the fork's files.
If you restart between the two steps, the Remeha Home entities are unavailable until the fork is installed and Home Assistant is restarted again.

If you install manually instead, simply replace the files in `custom_components/remeha_home` with the ones from this fork and restart.

After the switch, you can choose the [hot water boost](#hot-water-boost) method under **Configure**; the integration does not need to be set up again.

### Install manually

1. Install this platform by creating a `custom_components` folder in the same folder as your configuration.yaml, if it doesn't already exist.
2. Create another folder `remeha_home` in the `custom_components` folder. Copy all files from `custom_components/remeha_home` into the `remeha_home` folder.
3. Restart Home Assistant.

## Setup
1. In Home Assistant click on `Settings`
1. Click on `Devices & Services`
1. Click on `+ Add integration`
1. Search for and select `Remeha Home`
1. Enter your email address and password
1. Click "Next"
1. Optionally, click `Configure` on the integration to choose the [hot water boost](#hot-water-boost) method and duration
1. Enjoy

## API documentation
For information on the Remeha Home API see [API documentation](documentation/api.md).

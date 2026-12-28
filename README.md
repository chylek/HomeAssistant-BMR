# HomeAssistant-BMR

## IMPORTANT INFO
This is a fork and WORK IN PROGRESS. The original plugin is available [here](https://github.com/slesinger/HomeAssistant-BMR)
Documentation is not fully updated yet, but the plugin is working with the latest Home Assistant version and
the configuration is done via the UI.

Every circuit is automatically added as a climate entity, and a binary sensor is added for HDO state.
Schedules cannot be changed from Home Assistant, only the target temperature can be changed. 

**The approach for target temperature override is very different from the original plugin.**
The integration now uses the BMR-native manual temperature offset feature. The integration checks periodically
if the temperature override still applies the correct offset from the schedule. If not, it will reapply the override. This means the target temperature cannot be changed using the BMR controller or physical controls on
the temperature sensors. You have to change it in Home Assistant, otherwise the integration will keep changing it back to its value. You should be always able to remove the override by switching the Climate entity to Auto mode.

Since the BMR Controller works a bit slow when updating the target temperature and the user offset, the integration
takes its time enforcing it (up to 5 minutes). This is to prevent the controller from getting confused and not applying the offset correctly. 

There are also other changes under the hood - a DataUpdateCoordinator is used to manage the updates efficiently, the plugin is now async, the client library is built-in.

## About the Project
This integration allows connecting the BMR HC64 controller to Home Assistant, enabling heating control, ventilation management, and sensor readings via the Home Assistant UI.

## Installation
### HACS
The recommended installation method is via [HACS](https://github.com/custom-components/hacs).
1. Add the repository to HACS.
2. Install the BMR HC64 integration.
3. Restart Home Assistant.

### Manual Installation
1. Download or clone this repository.
2. Copy the `custom_components/bmr` folder to your Home Assistant `config/custom_components/` directory.
3. Restart Home Assistant.

## Configuration
The integration is configurable through the Home Assistant UI.
1. Navigate to **Settings -> Devices & Services -> Add Integration**.
2. Select **BMR HC64**.
3. Enter the controller’s URL, username, and password. Check the box if your system supports cooling (and not only heating). 
   The URL is the address you open the BMR web interface with, e.g. `http://192.168.1.113`, including the port if the
   web server doesn't run on port 80 (e.g. `http://192.168.2.200:20500`). `http://` is added if you leave it out.
4. Complete the setup.

You don't need to be logged in to the BMR web interface while adding the integration - it logs in by itself.

**Note:** the BMR controller has a single, global login. A BMR web interface left open and idle in a browser logs the
controller out after 15 minutes, for everyone including Home Assistant. The integration logs in again at its next
update, so you may see one failed update in the log, but it's better to close the BMR web interface when you're done.

## Provided Entities
### Binary Sensors
- **HDO - Low Tariff**: Indicates the state of the low electricity tariff.

### Sensors
- **Ventilation**: Ventilation speed.
- **CO2**: CO2 level in PPM. The controller now and then reads 0 for a moment, the last value is kept then. Unknown if zeros last over 5 minutes.
- **Outdoor temperature**: Temperature from the WTR01 module. Only created if the module is installed.

### Covers
- Each roller shutter is represented as a cover entity (blinds with tiltable slats also support tilt).
- The controller only accepts four positions: open, closed, slits and intermediate (the last two are configured in the
  BMR service menu), so the position slider moves the shutter to the nearest one. The actual position is reported in %.

### Ventilation
- A fan entity, only created if ventilation is enabled in the controller. The controller can't be told to run at a given
  power, it follows the ventilation program assigned to each day of the week, so this is what the entity changes:
  - **Preset** `Auto`: the weekly assignment from the controller. Any other preset assigns that program to the whole week
    (`CO2` switches to control by the CO2 sensor) until you choose `Auto` again, which puts the original assignment back.
  - **Speed** and **off** use the programs that run at one power all day (a single entry from 00:00 for 23:59) and pick
    the one with the nearest power. Create such programs on the controller (e.g. 0 %, 30 % and 100 %) to get them.
  - **Turn on** goes back to `Auto`.
- **Any speed from 0 to 100 %**: in the integration's options (**Configure**) choose one ventilation program that Home
  Assistant may overwrite. It is used only while a speed is set from Home Assistant (named `HA` on the controller), its
  original content is put back when you choose `Auto` or another preset. So it can also be a program you normally use.
  Choose `Auto` before you remove the integration, otherwise the program stays overwritten.
- It takes the ventilation unit about 2 minutes to react. The *Ventilation* sensor shows the actual power.
- Changing the assignment on the controller ends the override from Home Assistant within about a minute: the new
  assignment becomes `Auto` and an overwritten program gets its original content back.

### Climate Devices
- Each heating circuit is represented as a climate entity in Home Assistant.
- Supported modes:
  - **Auto**: Uses the schedule configured in the BMR HC64 controller.
  - **Heat**: Manual target temperature adjustment using a temperature offset. There is no point in setting this mode directly - set the target temperature instead!
  - **Off**: Adds the circuit to the "Summer" mode and enables the Summer mode globally if it wasn't active yet – basically turns off the circuits.
  - **Away**: Adds the circuit to the "Low" mode and enables the Low mode globally if it wasn't active yet. The integration doesn't support changing the Low mode's temperature.
- Attributes:
  - **hvac_mode**: Built-in attribute indicating the current mode.
  - **current_temperature**: The current temperature of the circuit as reported by BMR.
  - **target_temperature**: The target temperature of the circuit. This is the temperature that the circuit will try to reach. This may be temporarily different from the temperature reported by BMR if there are any changes being applied.
  - **assigned_to_away**: True if the circuit is assigned to the Away mode and will switch to the Away mode when the global Away/Low mode is enabled.
  - **assigned_to_summer**: True if the circuit is assigned to the Summer mode and will switch to the Summer mode when the global Summer mode is enabled.

### Switches
- **Away Mode**: A switch to enable or disable Away/Low mode globally for the system. This keeps all the circuit assignments intact.
- **Summer Mode**: A switch to enable or disable Summer mode globally for the system. This keeps all the circuit assignments intact.

## License
This project is licensed under the **Apache 2.0** license.

## Links
- Documentation: [GitHub](https://github.com/chylek/HomeAssistant-BMR)
- Home Assistant: [home-assistant.io](https://www.home-assistant.io/)


// Modified by Thalovant, 2026. The changes are listed in firmware/mark1/README.md.
// NOTE:  Version info can be found in ../lib/MycroftArduino/MycroftArduino.h

#include <avr/wdt.h>

#include "ClickEncoder.h"
#include "TimerOne.h"

#include "MycroftArduino.h"
#include "MycroftMouth.h"
#include "MycroftEyes.h"
#include "MycroftEncoder.h"
#include "MycroftMenu.h"
#include "HardwareTester.h"

#include "MouthProcessor.h"
#include "EyesProcessor.h"
#include "ArduinoProcessor.h"
#include "WeatherProcessor.h"
#include "HardwareTestProcessor.h"

#define BUTTON_PIN 2
#define SPEAKER_PIN 4
#define ENC1_PIN 14
#define ENC2_PIN 15

#define EYES_PIN 3
#define EYES_SIZE 24
#define EYES_TYPE NEO_GRB + NEO_KHZ800

#define MOUTH_CS1 7
#define MOUTH_WR 8
#define MOUTH_DATA 9
#define MOUTH_PLATES 4

#define SEC                             1000

// Held this long the knob asks the Pi to mute (or unmute) the microphone: it sends "mic.mute.toggle".
#define MUTE_HOLD_TIME			(3*SEC)
// The faceplate's own menu opens when the knob is held longer than that.
#define MENU_HOLD_TIME			(7*SEC)
#define MENU_TIME_OUT		        (5*SEC)


// Uncomment any of these defines when debugging
// #define DEBUG_BUTTON_STATE


// Must be initialized first
MycroftArduino	arduino(SPEAKER_PIN);
MycroftArduino*	MycroftArduino::m_instance = &arduino;

MycroftEncoder	encoder(ENC1_PIN, ENC2_PIN, BUTTON_PIN);
MycroftEncoder*	MycroftEncoder::m_instance = &encoder;

MycroftEyes	eyes(EYES_SIZE, EYES_PIN, EYES_TYPE);
MycroftEyes*	MycroftEyes::m_instance = &eyes;

MycroftMouth	mouth(MOUTH_CS1, MOUTH_WR, MOUTH_DATA, MOUTH_PLATES);
MycroftMouth*	MycroftMouth::m_instance = &mouth;

MycroftMenu	menu(MOUTH_CS1, MOUTH_WR, MOUTH_DATA, ENC1_PIN, ENC2_PIN, BUTTON_PIN);
HardwareTester	hardwareTester;

MouthProcessor		mouthProcessor;
EyesProcessor		eyesProcessor;
ArduinoProcessor	arduinoProcessor(arduino);
WeatherProcessor	weatherProcessor;
HardwareTestProcessor	hardwareTestProcessor(hardwareTester);
BaseProcessor*		processors[] = {
				&mouthProcessor,
				&eyesProcessor,
				&arduinoProcessor,
				&weatherProcessor,
				&hardwareTestProcessor
			};

// A watchdog reset leaves the watchdog running at its shortest period: it is switched off before anything else, or
// the chip would restart for ever.
void watchdogOffEarly() __attribute__((naked, used, section(".init3")));
void watchdogOffEarly() {
	MCUSR = 0;
	wdt_disable();
}

// -- the serial line ---------------------------------------------------------------------------------------------
//
// It starts as it always has: 9600 baud, every command echoed. A Pi that knows better asks for more:
//   system.echo=0     answer each command with `ok <characters received>` instead of echoing it, once it is done
//   system.baud=N     9600 or 19200 from after this command's answer
//   system.ping       nothing but the answer
//   system.watch=S    go to sleep after S seconds without a command (0 to 3600)
// Both revert by themselves when no command has been understood for LINK_TIMEOUT: a Pi program that stopped, or
// came back at 9600, finds the stock line again.
// 19200 is the ceiling: drawing the eyes stops interrupts for about 0.72 ms, and a character is lost when a fourth
// one begins before the first of the three the serial port can hold has been read: after about 1.05 ms at 19200,
// but already after 0.53 ms at 38400.

// Longer lines are cut. The room is set aside at start and never grows: a buffer that grows has to be moved, and
// there is not enough memory to hold it twice. (The Pi sends 60 characters at most.)
#define LINE_LIMIT			96
#define STOCK_BAUD			9600L
#define LINK_TIMEOUT			(15UL*SEC)
// A line left unfinished for this long is taken as it is.
#define LINE_TIMEOUT			(1UL*SEC)
// The eyes are not drawn while a line is arriving (this long after its latest byte).
#define LINE_QUIET			20UL

static String		command;
static unsigned long	lineLastByte = 0;
static bool		echoCommands = true;
static long		linkBaud = STOCK_BAUD;
static unsigned long	linkLastCommand = 0;
// system.watch=<seconds>: after that long without a command the face goes to sleep and says `face.asleep`, so that
// a Pi that stopped, or crashed, is not left with a face that looks awake. 0, as at start: never.
static unsigned long	watchMillis = 0;
static bool		asleep = false;

static void timerIsr() {
	encoder.isr();
}

void initSerial() {
	Serial.begin(STOCK_BAUD);
	while (!Serial)
            ;
	Serial.flush();
	Serial.println(F("Mycroft Mark 1 v" ENCLOSURE_VERSION_STRING " - Connected"));
}

static void changeBaud(long baud) {
	Serial.flush();				// what is waiting goes out at the old rate
	Serial.end();
	Serial.begin(baud);
	linkBaud = baud;
}

void setup() {
	command.reserve(LINE_LIMIT - 1);
	initSerial();
	eyesProcessor.setup();
	arduinoProcessor.setup();
	Timer1.initialize(1000);
	Timer1.attachInterrupt(timerIsr);
	wdt_enable(WDTO_4S);			// a hung chip restarts itself
}
static void scrollVolume(MycroftEncoder::Direction d) {
	if (d == MycroftEncoder::Direction::RIGHT) {
		Serial.println(F("volume.up"));
	} else if (d == MycroftEncoder::Direction::LEFT) {
		Serial.println(F("volume.down"));
	}
}

static void scrollMenu(MycroftEncoder::Direction d) {
	if (d == MycroftEncoder::Direction::RIGHT) {
		menu.updateOptionIndex(false);
	} else if (d == MycroftEncoder::Direction::LEFT) {
		menu.updateOptionIndex(true);
	}
	menu.drawText();
}

static void scrollBrightness(MycroftEncoder::Direction d) {
	if (d == MycroftEncoder::Direction::RIGHT) {
		eyes.incrementBrightness(true);
		menu.syncBrightness();
		menu.drawText();
	} else if (d == MycroftEncoder::Direction::LEFT) {
		eyes.incrementBrightness(false);
		menu.syncBrightness();
		menu.drawText();
	}
}

static bool		bWasClicked = false;
static bool		bHasTriggered = false;
static bool		bButtonPressed = false;
static unsigned long	timeReleased = 0;
static unsigned long    timeLastInteract = 0;
static bool		bMuteSent = false;

static void handleButton() {

	// Button is a little finicky.  Require a state be held for over
        // 20ms before it sticks.
	//
	if (encoder.getFramesHeld() > 5)
	{
#ifdef DEBUG_BUTTON_STATE
		Serial.println(F("button: held > 5"));
#endif
		if (!bButtonPressed)
		{
			bButtonPressed = true;
			bHasTriggered = false;
		}
		timeReleased = 0;	// reset for next usage
	}
	else if (!encoder.isClicked() && bButtonPressed)
	{
#ifdef DEBUG_BUTTON_STATE
		Serial.println(F("button: not clicked"));
#endif
		if (timeReleased == 0)
		{
#ifdef DEBUG_BUTTON_STATE
			Serial.println(F("button: start debounce timer"));
#endif
			timeReleased = millis();
		}
		else if (millis()-timeReleased > 5)
		{
#ifdef DEBUG_BUTTON_STATE
			Serial.println(F("button: released"));
#endif
			bButtonPressed = false;
			bMuteSent = false;
			timeReleased = 0;	// reset for next usage
		}
	}

	if (bButtonPressed) {
#ifdef DEBUG_BUTTON_STATE
		Serial.println(F("Button: pressed"));
#endif
		if (encoder.getFramesHeld() > 0 && encoder.getFramesHeld() < 10) {
#ifdef DEBUG_BUTTON_STATE
			Serial.println(F("Button: triggered"));
#endif
			bHasTriggered = false;
		}
		else if (encoder.getFramesHeld() >= 10 && !bHasTriggered) {
#ifdef DEBUG_BUTTON_STATE
			Serial.println(F("Button: triggered"));
#endif
			bHasTriggered = true;
			if (menu.isEntered()) {
#ifdef DEBUG_BUTTON_STATE
				Serial.println(F("Button: menu click"));
#endif
				bWasClicked = false;	// cancel generating message on button up
				menu.pressButton();
			}
			else
				bWasClicked = true;
		}
		if (encoder.getFramesHeld() >= MUTE_HOLD_TIME && !bMuteSent && !menu.isEntered()) {
			bMuteSent = true;
			bWasClicked = false;	// a hold is not a click
			Serial.println(F("mic.mute.toggle"));
		}
		if (encoder.getFramesHeld() >= MENU_HOLD_TIME) {
			bWasClicked = false;	// cancel generating message on button up
			timeLastInteract = millis();
                        eyes.on();
			menu.enter();
		}
	}
	else if (bWasClicked)
	{
#ifdef DEBUG_BUTTON_STATE
		Serial.println(F("Button: wasClicked"));
#endif
		bWasClicked = false;
		bHasTriggered = false;		// reset for next time
		Serial.println(F("mycroft.stop"));
	}
}

// Takes the bytes that have arrived. True when `command` holds a whole line.
static bool receiveLine() {
	while (Serial.available() > 0) {
		char c = (char) Serial.read();
		lineLastByte = millis();
		if (c == '\n')
			return true;
		if (c != '\r' && command.length() < LINE_LIMIT - 1)
			command += c;		// what does not fit is dropped, and the answer's count says so
	}
	return command.length() && millis() - lineLastByte > LINE_TIMEOUT;
}

// Empties the line buffer, and gets a new one if the mouth took it for its text.
static void clearLine() {
	command = "";
	command.reserve(LINE_LIMIT - 1);	// nothing to do when it is there already
}

// Our convention is: class.command=param
// Ex:
//	mouth.reset
//	mouth.text=abc
//	eyes.blink=l
static void handleCommand() {
	unsigned int	received = command.length();
	long		newBaud = 0;
	bool		known = false;

	if (echoCommands) {
		Serial.print(F("Command: "));
		Serial.println(command);
	}
	if (strncmp_P(command.c_str(), PSTR("system.echo="), 12) == 0) {
		echoCommands = command.charAt(12) != '0';
		known = true;
	} else if (strncmp_P(command.c_str(), PSTR("system.baud="), 12) == 0) {
		long wanted = atol(command.c_str() + 12);
		if (wanted == 9600L || wanted == 19200L) {
			newBaud = wanted;
			known = true;
		}
	} else if (strncmp_P(command.c_str(), PSTR("system.watch="), 13) == 0) {
		watchMillis = (unsigned long) constrain(atol(command.c_str() + 13), 0L, 3600L) * SEC;
		known = true;
	} else {
		for (BaseProcessor *i : processors) {
			if ((i == &mouthProcessor || i == &weatherProcessor)
			    && menu.isEntered())
				continue;   // no mouth movements while MENU is showing

			if (i->tryProcess(command)) {
				known = true;
				break;
			}
		}
	}
	if (known) {
		linkLastCommand = millis();
		asleep = false;
	}
	if (!echoCommands) {
		Serial.print(F("ok "));
		Serial.println(received);
	}
	if (newBaud && newBaud != linkBaud)
		changeBaud(newBaud);
	clearLine();
}

static void checkLink() {
	if ((linkBaud != STOCK_BAUD || !echoCommands) && millis() - linkLastCommand > LINK_TIMEOUT) {
		echoCommands = true;
		clearLine();
		if (linkBaud != STOCK_BAUD)
			changeBaud(STOCK_BAUD);
	}
}

static void checkWatch() {
	if (!watchMillis || asleep || menu.isEntered() || millis() - linkLastCommand <= watchMillis)
		return;
	asleep = true;
	eyes.startEffect(MycroftEyes::PULSE, 0x2A2D36, 5000);	// a slow, dim breath
	mouth.reset();
	mouth.lips(8, 0);
	Serial.println(F("face.asleep"));
}

void loop() {
	wdt_reset();

	if (receiveLine()) {
		handleCommand();
	}
	checkLink();
	checkWatch();

	// Everything else goes on while a line arrives: the knob, the animations.
	handleButton();
	if (menu.checkTest()) {
		hardwareTester.run(encoder, eyes, mouth, arduino);
		menu.finishTest();
	}

	MycroftEncoder::Direction dir = encoder.getDirection();
	if (menu.isEntered()) {
		if (dir == MycroftEncoder::Direction::NONE) {
			// check for timeout
			if (millis()-timeLastInteract > MENU_TIME_OUT) {
				// Auto-exit the menu
				menu.exitMenu();
			}
		} else {
			timeLastInteract = millis();

			if (menu.getCurrentMenu() == MycroftMenu::MAIN
			    || menu.getCurrentMenu() == MycroftMenu::RESET_UNIT
			    || menu.getCurrentMenu() == MycroftMenu::ALLOW_SSH) {
				scrollMenu(dir);
			} else if (menu.getCurrentMenu() == MycroftMenu::BRIGHTNESS){
				scrollBrightness(dir);
			}
		}
	}
	else {
		scrollVolume(dir);
		if (!command.length() || millis() - lineLastByte > LINE_QUIET)
			eyes.updateAnimation();
		mouth.update();
		if (mouth.getState() != MycroftMouth::NONE && eyes.currentAnim == MycroftEyes::SPIN) {
			eyes.reset();
		}
	}
}

// Modified by Thalovant, 2026. The changes are listed in firmware/mark1/README.md.
/**                                                                         
#Copyright 2017, Mycroft AI, Inc.
#
#Licensed under the Apache License, Version 2.0 (the "License");
#you may not use this file except in compliance with the License.
#You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
#Unless required by applicable law or agreed to in writing, software
#distributed under the License is distributed on an "AS IS" BASIS,
#WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#See the License for the specific language governing permissions and
#limitations under the License.
**/
#include "MycroftEyes.h"

// Open eyes at rest are drawn again this often, in case noise on the wire changed one. (They used to be drawn
// without a pause, which kept interrupts off two fifths of the time.)
#define REFRESH_MS	500UL

MycroftEyes::MycroftEyes(uint16_t length, uint8_t pin, neoPixelType type) :
	neoPixel(length, pin, type),
	MAX(neoPixel.numPixels()/2)
{
}

void MycroftEyes::updateAnimation() {
	switch (currentAnim) {
	case NONE:
		if (currentState == OPEN && millis() - lastDraw >= REFRESH_MS) {
			this->on();
		}
		break;
	case VOLUME:
                if (millis() > nextTime) {
		    currentAnim = NONE;
		    if (currentState == OPEN) {
			this->on();
		    }
		}
		break;
	case FLASH:
	case PULSE:
		drawEffect();
		break;
	case FADE:
		drawFade();
		break;
	case TIMEDSPIN:
                if (millis() > endTime) {
			this->off();
		}
		else {
			runAnim();
		}
		break;
	default:
		runAnim();
	}
}

void MycroftEyes::setup() {
	bright = 30;
	neoPixel.begin();
	color = neoPixel.Color(112, 101, 106);       // #706569 soft tan/gray, matches upload.sh
	neoPixel.setBrightness(bright);
	currentAnim = NONE;
	startAnim(SPIN, BOTH);
}

void MycroftEyes::setEyePixels(Side side, uint8_t pixels) {
	currentSide = side;
	setEyePixels(pixels);
}

void MycroftEyes::timedSpin(int length) {
	endTime = millis() + length;
	startAnim(TIMEDSPIN, BOTH);
}

void MycroftEyes::setPixel(uint8_t pixel, uint32_t color) {
        if (pixel < neoPixel.numPixels()) {
            currentAnim = NONE;
            currentState = CUSTOM;
            neoPixel.setPixelColor(pixel, color);
            neoPixel.show();
        }
}

void MycroftEyes::setEyePixels(uint8_t pixels) {
	currentAnim = VOLUME;
	for (uint16_t j = 0; j < MAX; j++) {
		if (j <= pixels) {
			if (currentSide == LEFT || currentSide == BOTH) {
				neoPixel.setPixelColor(j, color);
			}
			if (currentSide == RIGHT || currentSide == BOTH) {
				neoPixel.setPixelColor(j+MAX, color);
			}
		}
		else {
			if (currentSide == LEFT || currentSide == BOTH) {
				neoPixel.setPixelColor(j, 0);
			}
			if (currentSide == RIGHT || currentSide == BOTH) {
				neoPixel.setPixelColor(j+MAX, 0);
			}
		}
	}
	neoPixel.show();
	nextTime = millis() + 3000;     // show volume level for 3 secs
}

void MycroftEyes::set(Side side, uint32_t color) {
	const byte NUM_PIX = neoPixel.numPixels();
	const byte BEGIN = rightOn(side) ? 0 : NUM_PIX/2;
	const byte END = leftOn(side) ? NUM_PIX : NUM_PIX/2;

	for (uint16_t i = 0; i < NUM_PIX; i++) {
		neoPixel.setPixelColor(i, (i >= BEGIN && i < END) ? color : 0);
	}
	neoPixel.show();		// all at once: no visible wipe, and one pause of the interrupts, not twenty four
	lastDraw = millis();
}

void MycroftEyes::set(uint32_t color) {
	set(BOTH, color);
}

void MycroftEyes::fill(uint8_t pixel) {
	if (pixel == (neoPixel.numPixels() - 1)) {
		this->reset();
	}
	else {
                // prevent animation from overwritting
		currentAnim = NONE;
		currentState = CUSTOM;

		for (uint16_t i = 0; i < neoPixel.numPixels(); i++) {
			neoPixel.setPixelColor(i, i <= pixel ? color : 0);
		}
		neoPixel.show();
	}
}

void MycroftEyes::updateColor(uint8_t r, uint8_t g, uint8_t b) {
	uint32_t wanted = neoPixel.Color(r, g, b);
	uint32_t shown = currentAnim == FADE ? fadeShown : color;
	bool fades = fadeTime && currentState == OPEN && !isQueued && (currentAnim == NONE || currentAnim == FADE);

	color = wanted;
	if (fades && wanted != shown) {
		fadeFrom = fadeShown = shown;
		effectStart = millis();
		currentAnim = FADE;
		return;
	}
	if (inEffect() || currentAnim == FADE) {
		currentAnim = NONE;
		currentState = OPEN;
	}
	this->on();
}

void MycroftEyes::setFade(long ms) {
	fadeTime = (uint16_t) constrain(ms, 0L, 2000L);
}

void MycroftEyes::drawFade() {
	unsigned long now = millis(), t = now - effectStart;

	if (t >= fadeTime) {
		currentAnim = NONE;
		this->on();
		return;
	}
	if (now - lastDraw < 20)		// fifty steps a second are smooth, and leave the serial port alone
		return;
	uint16_t share = (uint16_t) ((t << 8) / fadeTime);
	uint32_t mixed = 0;
	for (int8_t shift = 16; shift >= 0; shift -= 8) {
		long a = (fadeFrom >> shift) & 0xFF, b = (color >> shift) & 0xFF;
		mixed |= (uint32_t) (a + (((b - a) * share) >> 8)) << shift;
	}
	fadeShown = mixed;
	this->set(mixed);
}

void MycroftEyes::startEffect(Animation effect, uint32_t colour, long ms) {
	isQueued = false;
	currentAnim = effect;
	currentState = OPEN;
	effectColor = colour & 0xFFFFFF;
	effectTime = (uint16_t) constrain(ms, 100L, 10000L);
	effectStart = millis();
	effectStep = 0xFF;
	drawEffect();
}

void MycroftEyes::drawEffect() {
	unsigned long t = millis() - effectStart;
	uint8_t step;
	uint32_t colour;

	if (currentAnim == FLASH) {
		step = (t / effectTime) & 1;
		colour = step ? 0 : effectColor;
	} else {
		// 32 steps a period: from full down to about a tenth and back
		step = (uint8_t) ((t % effectTime) * 32 / effectTime);
		uint16_t share = 256 - (step < 16 ? step : 31 - step) * 15;
		colour = neoPixel.Color((((effectColor >> 16) & 0xFF) * share) >> 8,
					(((effectColor >> 8) & 0xFF) * share) >> 8,
					((effectColor & 0xFF) * share) >> 8);
	}
	if (step != effectStep) {
		effectStep = step;
		this->set(colour);
	}
}

bool MycroftEyes::incrementBrightness(bool up) {
	if (up && (bright < MAX_EYE_BRIGHTNESS)) {
		updateBrightness(bright + 1);
	} else if (!up && bright > MIN_EYE_BRIGHTNESS) {
		updateBrightness(bright - 1);
	} else {
		// Can't go lower/higher
		return false;
	}
	return true;
}

void MycroftEyes::updateBrightness(uint8_t level) {
	this->bright = level;
	Serial.println(F("update"));
	Serial.println(bright);
	neoPixel.setBrightness(bright);
	if (inEffect()) {
		effectStep = 0xFF;	// draw it again at the new brightness
		drawEffect();
	} else if (currentAnim == FADE) {
		this->set(fadeShown);	// the fade goes on at the new brightness
	} else if (currentAnim != NONE || currentState != OPEN) {
		neoPixel.show();	// a volume bar, a squint, a blink: the same picture at the new brightness
	} else {
		this->on();
	}
}

uint16_t MycroftEyes::mod(long a, long b) {
	return (uint16_t) ((a % b + b) % b);
}

void MycroftEyes::reset() {
	if (currentAnim == SPIN || currentAnim == TIMEDSPIN) {
		startAnim(REFILL, currentSide);
	}
	else {
		this->on();
		currentState = OPEN;
		currentAnim = NONE;
	}
}

void MycroftEyes::on() {
	this->set(color);
}

void MycroftEyes::off() {
        // prevent animation from overwritting
        currentAnim = NONE;
        currentState = CUSTOM;
	this->set(0);
}

bool MycroftEyes::leftOn(Side side) {
	return side == BOTH || side == LEFT;
}

bool MycroftEyes::rightOn(Side side) {
	return side == BOTH || side == RIGHT;
}

void MycroftEyes::insertTransition(Animation transition, Animation anim, Side side) {
	queuedAnim = anim;
	queuedSide = side;
	isQueued = true;
	if (transition == WIDEN) {
		startAnim(WIDEN, BOTH);
	}
	else if (transition == UNLOOK) {
		startAnim(UNLOOK, lookSide);
	}
}

void MycroftEyes::startAnim(Animation anim, Side side) {
	if (currentState == NARROWED && anim != WIDEN) {
		insertTransition(WIDEN,anim, side);
		return;
	}
	if (currentState == LOOKING && anim != UNLOOK) {
		insertTransition(UNLOOK, anim, side);
		return;
	}
	animSetup(anim, side);
	runAnim();
}

void MycroftEyes::endAnim(State endState) {
	currentState = endState;
	currentAnim = NONE;
	if (endState == OPEN && !isQueued) {
		neoPixel.show();	// the animation's last step, then all of the eye
		this->on();
	}
	checkQueued();
}

void MycroftEyes::animSetup(Animation anim, Side side) {
	currentAnim = anim;
	if (currentAnim == LOOK) {
		lookSide = side;
	}
	currentSide = side;
	if (currentAnim != WIDEN && currentAnim != UNLOOK && currentAnim != REFILL) {
		this->on();
	}
	currentState = ANIMATING;
	resetVars();
}

void MycroftEyes::runAnim() {
	if (millis() >= nextTime) {
		switch(currentAnim) {
		case LOOK:
			renderLook(false);
			break;
		case UNLOOK:
			renderLook(true);
			break;
		case BLINK:
			renderNarrow(back);
			break;
		case NARROW:
			renderNarrow(false);
			break;
		case WIDEN:
			renderNarrow(true);
			break;
		case SPIN:
                        renderSpin();
			break;
		case TIMEDSPIN:
                        renderSpin();
			break;
		case REFILL:
			renderRefill();
			break;
		default:
		    break;
		}
		neoPixel.show();
		updateCounters();
		nextTime = millis() + delayTime;
	}
}

void MycroftEyes::updateCounters() {
	switch(currentAnim) {
	case LOOK:
		updateLook(false);
		break;
	case UNLOOK:
		updateLook(true);
		break;
	case NARROW:
		updateNarrow();
		break;
	case WIDEN:
		updateWiden();
		break;
	case BLINK:
		updateBlink();
		break;
	case SPIN:
		updateSpin();
		break;
	case TIMEDSPIN:
	    updateSpin();
		break;
	case REFILL:
		updateRefill();
		break;
	default:
		break;
	}
}

void MycroftEyes::checkQueued() {
	if (isQueued) {
		isQueued = false;
		startAnim(queuedAnim, queuedSide);
	}
}

void MycroftEyes::updateLook(bool unlook) {
	pos = unlook ? pos -1 : pos + 1;
	int dir = unlook ? -1 : 1;
	if (pos == endPos) {
		endAnim(unlook ? OPEN : LOOKING);
		return;
	}
	r1 = (r1 + dir) <= MAX ? r1 + dir : 0;
	r2 = (r2 - dir) >= 0 ? r2 - dir : MAX;
}

void MycroftEyes::renderLook(bool unlook) {
	c = unlook ? color : 0;
	neoPixel.setPixelColor(r1, c);
	neoPixel.setPixelColor(r2, c);
	neoPixel.setPixelColor(mod(r1+leftJump, MAX) + MAX, c);
	neoPixel.setPixelColor(mod(r2 + leftJump, MAX) + MAX, c);
}

void MycroftEyes::updateNarrow() {
	narrowPos++;
	if (narrowPos >= 2) {
		endAnim(NARROWED);
		return;
	}
}

void MycroftEyes::updateWiden() {
	narrowPos--;
	if (narrowPos < 0) {
		endAnim(OPEN);
		return;
	}
}

void MycroftEyes::updateBlink() {
	if (!back) {
		narrowPos++;
		if (narrowPos > 2) {
			back = true;
		}
	}
	else {
		narrowPos--;
		if (narrowPos <=0) {
			endAnim(OPEN);
		}
	}
}

void MycroftEyes::updateSpin() {
	lastPos = pos;
	pos++;
	if (pos >= MAX) {
		pos = 0;
	}
}

void MycroftEyes::renderSpin() {
	if (currentSide == RIGHT || currentSide == BOTH) {
		neoPixel.setPixelColor(pos, color);
		neoPixel.setPixelColor(lastPos, 0);
	}
	if (currentSide == LEFT || currentSide == BOTH) {
		neoPixel.setPixelColor(pos + leftJump, color);
		neoPixel.setPixelColor(lastPos + leftJump, 0);
	}
}

void MycroftEyes::updateRefill() {
	pos++;
	if (pos == initialPos) {
		endAnim(OPEN);
	}
	if (pos >= MAX) {
		pos = 0;
	}
}

void MycroftEyes::renderRefill() {
	if (currentSide == RIGHT || currentSide == BOTH) {
		neoPixel.setPixelColor(pos, color);
	}
	if (currentSide == LEFT || currentSide == BOTH) {
		neoPixel.setPixelColor(pos + leftJump, color);
	}
}

void MycroftEyes::renderNarrow(bool widen) {
	c = widen ? color : 0;
	if (currentSide == RIGHT || currentSide == BOTH) {
		setEyeNarrow(narrowPos, 0);
	}
	if (currentSide == LEFT || currentSide == BOTH) {
		setEyeNarrow(narrowPos, MAX);
	}
}

void MycroftEyes::setEyeNarrow(char position, byte offset) {
	neoPixel.setPixelColor(0   + position + offset, c);
	neoPixel.setPixelColor(MAX - position - 1 + offset, c);
	neoPixel.setPixelColor(MAX/2 + position + offset, c);
	neoPixel.setPixelColor(MAX/2 - position - 1 + offset, c);
}

void MycroftEyes::setLookVars(Side side, bool unlook) {
	pos = unlook ? 6 : 0;
	switch(side) {
		case UP:
			startPos = unlook ? 11 : 5;
			break;
		case DOWN:
			startPos = unlook ? 5 : 11;
			break;
		case LEFT:
			startPos = unlook ? 2 : 8;
			break;
		case RIGHT:
			startPos = unlook ? 8 : 2;
			break;
		case CROSS:
			startPos = unlook ? 8 : 2;
			break;
		default:
		    break;
	}
	endPos = unlook ? 0 : 6;
	r1 = startPos;
	r2 = startPos + 1 > 11 ? 0 : startPos + 1;
}

void MycroftEyes::setDelayTime(uint8_t delay) {
	delayTime = delay;
}

void MycroftEyes::resetVars() {
	leftJump = 0;
	nextTime = 0;
	switch(currentAnim) {
	case BLINK:
		narrowPos = 0;
		back = false;
		setDelayTime(35);
		break;
	case LOOK:
		setLookVars(currentSide, false);
		if (currentSide == CROSS) {
			leftJump = 6;
		}
		setDelayTime(70);
		break;
	case UNLOOK:
		setLookVars(currentSide, true);
		if (currentSide == CROSS) {
			leftJump = 6;
		}
		setDelayTime(70);
		break;
	case NARROW:
		narrowPos = 0;
		setDelayTime(140);
		break;
	case WIDEN:
		narrowPos = 2;
		setDelayTime(140);
		break;
	case SPIN:
		pos = 0;
		setDelayTime(60);
		break;
	case TIMEDSPIN:
		pos = 0;
		setDelayTime(60);
		break;
	case REFILL:
		initialPos = pos;
		setDelayTime(60);
		break;
	default:
	    break;
	}
	leftJump = MAX + leftJump;
}

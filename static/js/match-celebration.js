(() => {
    let hasCelebrated = false;

    function celebrateMatchWinner() {
        if (hasCelebrated ||
            (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches)) {
            return;
        }
        hasCelebrated = true;

        const canvas = document.createElement("canvas");
        canvas.setAttribute("aria-hidden", "true");
        Object.assign(canvas.style, {
            position: "fixed",
            inset: "0",
            width: "100%",
            height: "100%",
            pointerEvents: "none",
            zIndex: "9999"
        });
        document.body.appendChild(canvas);

        const context = canvas.getContext("2d");
        if (!context) {
            canvas.remove();
            return;
        }

        let width = window.innerWidth;
        let height = window.innerHeight;
        let pixelRatio = Math.min(window.devicePixelRatio || 1, 2);
        let previousFrameAt = performance.now();
        let nextLaunchAt = previousFrameAt;
        const rockets = [];
        const particles = [];
        const colors = [
            "#b71c1c",
            "#b85c00",
            "#8c7200",
            "#1b6d32",
            "#006b65",
            "#174b91",
            "#602080",
            "#9b1748",
            "#37474f"
        ];
        const startedAt = performance.now();
        const launchUntil = startedAt + 4800;
        const finishAt = startedAt + 8200;

        function resizeCanvas() {
            width = window.innerWidth;
            height = window.innerHeight;
            pixelRatio = Math.min(window.devicePixelRatio || 1, 2);
            canvas.width = width * pixelRatio;
            canvas.height = height * pixelRatio;
            context.setTransform(pixelRatio, 0, 0, pixelRatio, 0, 0);
        }

        function launchRocket() {
            const flightFrames = 48 + Math.random() * 24;
            const targetY = height * (0.14 + Math.random() * 0.38);
            const gravity = 0.085;
            const startY = height - 22;
            const startX = width * (0.12 + Math.random() * 0.76);

            const rocket = {
                x: startX,
                y: startY,
                previousX: startX,
                previousY: startY,
                trail: [{ x: startX, y: startY }],
                targetY,
                velocityY: (targetY - startY - 0.5 * gravity * flightFrames * flightFrames) / flightFrames,
                velocityX: (Math.random() - 0.5) * 0.8,
                gravity,
                color: colors[Math.floor(Math.random() * colors.length)]
            };
            rockets.push(rocket);
            createLaunchSparks(rocket);
        }

        function createLaunchSparks(rocket) {
            const ignitionColors = ["#7f1d1d", "#8c4a00", "#665500", rocket.color];
            for (let index = 0; index < 12; index += 1) {
                const angle = -Math.PI / 2 + (Math.random() - 0.5) * 1.15;
                const speed = 1.1 + Math.random() * 2.4;
                const life = 12 + Math.random() * 12;
                particles.push({
                    x: rocket.x,
                    y: rocket.y,
                    previousX: rocket.x,
                    previousY: rocket.y,
                    velocityX: Math.cos(angle) * speed,
                    velocityY: Math.sin(angle) * speed,
                    life,
                    maxLife: life,
                    color: ignitionColors[Math.floor(Math.random() * ignitionColors.length)],
                    size: 1.2 + Math.random() * 1.4
                });
            }
        }

        function createBurst(rocket) {
            const count = 64 + Math.floor(Math.random() * 32);
            for (let index = 0; index < count; index += 1) {
                const angle = Math.PI * 2 * index / count + (Math.random() - 0.5) * 0.08;
                const speed = 2.1 + Math.random() * 4.4;
                const color = Math.random() < 0.35
                    ? rocket.color
                    : colors[Math.floor(Math.random() * colors.length)];
                const life = 52 + Math.random() * 42;
                particles.push({
                    x: rocket.x,
                    y: rocket.y,
                    previousX: rocket.x,
                    previousY: rocket.y,
                    velocityX: Math.cos(angle) * speed,
                    velocityY: Math.sin(angle) * speed,
                    life,
                    maxLife: life,
                    color,
                    size: 1.2 + Math.random() * 1.8
                });
            }
        }

        function drawRocket(rocket) {
            context.save();
            context.shadowColor = rocket.color;
            context.shadowBlur = 16;
            for (let index = 1; index < rocket.trail.length; index += 1) {
                const previous = rocket.trail[index - 1];
                const current = rocket.trail[index];
                const progress = index / (rocket.trail.length - 1);
                context.globalAlpha = 0.12 + progress * 0.68;
                context.strokeStyle = rocket.color;
                context.lineWidth = 1 + progress * 2.2;
                context.beginPath();
                context.moveTo(previous.x, previous.y);
                context.lineTo(current.x, current.y);
                context.stroke();
            }
            context.globalAlpha = 1;
            context.fillStyle = rocket.color;
            context.beginPath();
            context.arc(rocket.x, rocket.y, 4, 0, Math.PI * 2);
            context.fill();
            context.restore();
        }

        function animate(now) {
            const frameScale = Math.min((now - previousFrameAt) / 16.67, 2.5);
            previousFrameAt = now;
            context.clearRect(0, 0, width, height);

            if (now < launchUntil && now >= nextLaunchAt) {
                launchRocket();
                nextLaunchAt = now + 300 + Math.random() * 260;
            }

            for (let index = rockets.length - 1; index >= 0; index -= 1) {
                const rocket = rockets[index];
                rocket.previousX = rocket.x;
                rocket.previousY = rocket.y;
                rocket.x += rocket.velocityX * frameScale;
                rocket.y += rocket.velocityY * frameScale;
                rocket.velocityY += rocket.gravity * frameScale;
                rocket.trail.push({ x: rocket.x, y: rocket.y });
                if (rocket.trail.length > 12) {
                    rocket.trail.shift();
                }
                drawRocket(rocket);

                if (rocket.y <= rocket.targetY || rocket.velocityY >= 0) {
                    createBurst(rocket);
                    rockets.splice(index, 1);
                }
            }

            for (let index = particles.length - 1; index >= 0; index -= 1) {
                const particle = particles[index];
                particle.previousX = particle.x;
                particle.previousY = particle.y;
                particle.x += particle.velocityX * frameScale;
                particle.y += particle.velocityY * frameScale;
                particle.velocityY += 0.045 * frameScale;
                particle.velocityX *= Math.pow(0.985, frameScale);
                particle.life -= frameScale;

                if (particle.life <= 0) {
                    particles.splice(index, 1);
                    continue;
                }

                context.globalAlpha = particle.life / particle.maxLife;
                context.strokeStyle = particle.color;
                context.lineWidth = particle.size;
                context.beginPath();
                context.moveTo(particle.previousX, particle.previousY);
                context.lineTo(particle.x, particle.y);
                context.stroke();
            }
            context.globalAlpha = 1;

            if (now < finishAt) {
                window.requestAnimationFrame(animate);
            } else {
                window.removeEventListener("resize", resizeCanvas);
                canvas.remove();
            }
        }

        resizeCanvas();
        window.addEventListener("resize", resizeCanvas);
        window.requestAnimationFrame(animate);
    }

    window.celebrateMatchWinner = celebrateMatchWinner;

    if (document.querySelector('[data-match-winner="true"]')) {
        celebrateMatchWinner();
    }
})();
